"""OFDMA downlink tests on simulated signals only."""
import numpy as np
import pytest

from pluto_monitor.dsp import ofdm, ofdma, tdma
from pluto_monitor.dsp import single_carrier as sc
from pluto_monitor.dsp.channel import Channel
from pluto_monitor.dsp.modes import MODES, get_mode

FS = 1_000_000
by_mod = pytest.mark.parametrize("mod", [sc.QPSK, sc.QAM16], ids=lambda m: m.name)
by_allocation = pytest.mark.parametrize("allocation", ofdma.ALLOCATIONS)


def receive(frame, user, rng, captures=3, extra=None, **channel):
    wave = frame.waveform()
    results = []
    for _ in range(captures):
        iq = Channel(**channel).receive(wave, frame.capture_samples, FS, rng)
        if extra is not None:
            iq = iq + extra(iq.size, rng)
        results.append(ofdma.analyze(frame, iq, FS, user))
    return results


def values(results, key):
    return np.array([r[key] for r in results], dtype=float)


# ---- allocation and frame ------------------------------------------------------------------------


@pytest.mark.parametrize("users", [1, 2, 3, 4, 6, 8])
@by_allocation
def test_every_data_subcarrier_belongs_to_exactly_one_user(users, allocation):
    columns = ofdma.allocate(users, allocation)
    assert len(columns) == users
    assert all(c.size == ofdm.DATA.size // users for c in columns)
    assert np.array_equal(np.sort(np.concatenate(columns)), np.arange(ofdm.DATA.size))


def test_blocks_are_contiguous_and_interleaved_alternate():
    low, high = ofdma.allocate(2, "blocks")
    assert np.all(ofdm.DATA[low] < 0) and np.all(ofdm.DATA[high] > 0)  # user 1: lower half of the band
    first, second = ofdma.allocate(2, "interleaved")
    assert np.array_equal(first, np.arange(0, 48, 2)) and np.array_equal(second, np.arange(1, 48, 2))


@pytest.mark.parametrize("users", [0, 5, 7, 9])
def test_users_that_do_not_divide_the_subcarriers_are_rejected(users):
    with pytest.raises(ValueError):
        ofdma.OfdmaFrame(sc.QPSK, 1024, users)


def test_unknown_allocation_is_rejected():
    with pytest.raises(ValueError):
        ofdma.OfdmaFrame(sc.QPSK, 1024, 2, "random")


@by_mod
def test_frame_layout_puts_each_payload_on_its_own_subcarriers(mod):
    frame = ofdma.OfdmaFrame(mod, 4096, users=2)
    wave = frame.waveform()
    assert wave.size == frame.samples == ofdm.PREAMBLE_LEN + frame.symbols * ofdm.SYMBOL
    assert np.array_equal(wave[: ofdm.PREAMBLE_LEN], ofdm.PREAMBLE.astype(np.complex64))
    for share in frame.shares:
        cells = frame.grid[:, ofdm._DATA_IN_USED[share.data_columns]]
        assert np.array_equal(cells, share.data)
        # Each user needs twice the symbols of plain OFDM: half the subcarriers.
        assert share.needed_symbols == -(-share.coded.size // share.bits_per_symbol)
    assert np.array_equal(frame.grid[:, ofdm._PILOT_IN_USED], ofdm.pilot_values(frame.symbols))
    assert abs(np.mean(np.abs(wave[ofdm.PREAMBLE_LEN:]) ** 2) - 1) < 0.02


def test_each_user_carries_the_same_payload_as_its_tdma_slot():
    frame = ofdma.OfdmaFrame(sc.QAM16, 2048, users=2)
    slots = tdma.TdmaFrame(sc.QAM16, 2048, users=2).slots
    for share, slot in zip(frame.shares, slots):
        assert np.array_equal(share.message, slot.message)
    assert not np.array_equal(frame.shares[0].message, frame.shares[1].message)


@by_mod
def test_one_shared_preamble_makes_ofdma_shorter_than_tdma(mod):
    # Same payload per user: TDMA repeats preamble and header per slot, OFDMA has one preamble.
    shared = ofdma.OfdmaFrame(mod, 4096, users=2)
    slotted = tdma.TdmaFrame(mod, 4096, users=2)
    assert shared.samples < slotted.samples
    assert slotted.samples - shared.samples >= ofdm.PREAMBLE_LEN


def test_gap_follows_the_frame():
    frame = ofdma.OfdmaFrame(sc.QPSK, 1024, users=2, gap_samples=500)
    wave = frame.waveform()
    assert wave.size == frame.period == frame.samples + 500
    assert not np.any(wave[frame.samples:])
    assert frame.capture_samples == 2 * frame.period + 16


# ---- reception -----------------------------------------------------------------------------------


@by_mod
@by_allocation
def test_both_users_decode_their_own_payload(mod, allocation):
    frame = ofdma.OfdmaFrame(mod, 2048, users=2, allocation=allocation)
    rng = np.random.default_rng(1)
    for user in (1, 2):
        results = receive(frame, user, rng, snr_db=28, cfo_hz=3000, clock_ppm=20)
        assert np.all(values(results, "frame_ok") == 1)
        assert np.all(values(results, "ber") == 0) and np.all(values(results, "ber_coded") == 0)
        assert np.all(values(results, "user") == user)
        assert np.allclose(values(results, "throughput_bps"), 2048 * FS / frame.period)
        assert np.all(np.abs(values(results, "cfo_hz") - 3000) < 50)
        assert np.all(np.abs(values(results, "snr_db") - 28) < 2)


def test_four_users_each_decode():
    frame = ofdma.OfdmaFrame(sc.QPSK, 1024, users=4)
    rng = np.random.default_rng(2)
    for user in range(1, 5):
        assert np.all(values(receive(frame, user, rng, captures=2, snr_db=25), "frame_ok") == 1)


def test_throughput_counts_the_gap():
    frame = ofdma.OfdmaFrame(sc.QPSK, 1024, users=2, gap_samples=1000)
    result = receive(frame, 2, np.random.default_rng(3), captures=1, snr_db=30)[0]
    assert result["frame_ok"] == 1
    assert result["throughput_bps"] == pytest.approx(1024 * FS / (frame.samples + 1000))


def test_a_user_decodes_even_when_the_other_users_data_is_garbage():
    frame = ofdma.OfdmaFrame(sc.QAM16, 2048, users=2)
    other = frame.shares[1]
    garbage = np.random.default_rng(4).choice(sc.QAM16.constellation, size=other.data.shape)
    grid = frame.grid.copy()
    grid[:, ofdm._DATA_IN_USED[other.data_columns]] = garbage
    body = ofdm._to_time(grid, ofdm.USED)
    wave = np.concatenate([ofdm.PREAMBLE, np.concatenate([body[:, -ofdm.N_CP:], body], axis=1).ravel()])
    rng = np.random.default_rng(5)
    iq = Channel(snr_db=30).receive(wave, frame.capture_samples, FS, rng)
    assert ofdma.analyze(frame, iq, FS, 1)["frame_ok"] == 1
    assert ofdma.analyze(frame, iq, FS, 2)["frame_ok"] == 0


def _jammer_on_positive_subcarriers(size, rng, power):
    """Noise only on subcarriers +1..+26 (the upper half of the band)."""
    noise = rng.normal(size=size) + 1j * rng.normal(size=size)
    spectrum = np.fft.fft(noise)
    bins = np.fft.fftfreq(size) * ofdm.N_FFT
    spectrum[~((bins > 0.5) & (bins < 26.5))] = 0
    jam = np.fft.ifft(spectrum)
    return jam * np.sqrt(power) * 100 / np.sqrt(np.mean(np.abs(jam) ** 2))


def test_narrowband_interference_only_hurts_the_user_of_that_block():
    frame = ofdma.OfdmaFrame(sc.QPSK, 2048, users=2, allocation="blocks")
    rng = np.random.default_rng(6)
    jam = lambda size, g: _jammer_on_positive_subcarriers(size, g, power=0.5)
    lower = receive(frame, 1, rng, extra=jam, snr_db=30)
    upper = receive(frame, 2, rng, extra=jam, snr_db=30)
    assert np.all(values(lower, "frame_ok") == 1)
    assert np.all(values(upper, "frame_ok") == 0)
    assert np.all(values(lower, "snr_db") > values(upper, "snr_db") + 10)


def test_interleaving_spreads_the_same_interference_over_both_users():
    frame = ofdma.OfdmaFrame(sc.QPSK, 2048, users=2, allocation="interleaved")
    rng = np.random.default_rng(7)
    jam = lambda size, g: _jammer_on_positive_subcarriers(size, g, power=0.3)
    snr = [np.median(values(receive(frame, u, rng, extra=jam, snr_db=30), "snr_db")) for u in (1, 2)]
    assert abs(snr[0] - snr[1]) < 1.5


def test_no_signal_reports_nan_but_keeps_the_user():
    frame = ofdma.OfdmaFrame(sc.QPSK, 1024, users=2)
    rng = np.random.default_rng(8)
    noise = rng.normal(size=frame.capture_samples) + 1j * rng.normal(size=frame.capture_samples)
    result = ofdma.analyze(frame, noise, FS, 2)
    assert result["user"] == 2 and np.isnan(result["frame_ok"])
    assert np.isnan(ofdma.analyze(frame, np.zeros(100), FS, 1)["snr_db"])


def test_user_outside_the_frame_is_rejected():
    frame = ofdma.OfdmaFrame(sc.QPSK, 1024, users=2)
    with pytest.raises(ValueError):
        ofdma.analyze(frame, np.zeros(frame.capture_samples, complex), FS, 3)


# ---- mode registry -------------------------------------------------------------------------------

RF = {"sample_rate_hz": FS, "samples_per_frame": 4096, "data_bits": 2048, "users": 2, "gap_us": 0}


@pytest.mark.parametrize("name", ["OFDMA-QPSK", "OFDMA-16QAM"])
def test_mode_serves_every_user_through_the_registry(name):
    mode = get_mode(name)
    assert name in MODES and mode.multiuser and mode.controls == "ofdm"
    mode.validate(RF)
    wave = mode.build_waveform(RF)
    rng = np.random.default_rng(9)
    for user in (1, 2):
        iq = Channel(snr_db=25, cfo_hz=-1500).receive(wave, mode.capture_samples(RF), FS, rng)
        result = mode.measure(iq, RF, user)
        assert result["frame_ok"] == 1 and result["user"] == user


def test_mode_rejects_a_user_count_that_does_not_divide_the_subcarriers():
    with pytest.raises(ValueError):
        get_mode("OFDMA-QPSK").validate({**RF, "users": 5})


def test_mode_adds_the_gap():
    mode = get_mode("OFDMA-QPSK")
    rf = {**RF, "gap_us": 1000}
    assert mode.build_waveform(rf).size == mode._frame(RF).samples + 1000
