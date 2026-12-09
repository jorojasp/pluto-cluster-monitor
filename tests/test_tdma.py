"""TDMA downlink tests on simulated signals only."""
import json
from unittest.mock import Mock

import numpy as np
import pytest

from pluto_monitor.dsp import ofdm, tdma
from pluto_monitor.dsp import single_carrier as sc
from pluto_monitor.dsp.channel import Channel
from pluto_monitor.dsp.modes import get_mode
from pluto_monitor.services.acquisition import acquire_once, group_users, with_users
from pluto_monitor.web.service import _result_to_json

FS = 2_000_000
by_mod = pytest.mark.parametrize("mod", [sc.QPSK, sc.QAM16], ids=lambda m: m.name)


def receive(frame, user, rng, captures=4, **channel):
    wave = frame.waveform()
    return [
        tdma.analyze(frame, Channel(**channel).receive(wave, frame.capture_samples, FS, rng), FS, user)
        for _ in range(captures)
    ]


def values(results, key):
    return np.array([r[key] for r in results], dtype=float)


# ---- frame ----------------------------------------------------------------


def test_superframe_layout():
    frame = tdma.TdmaFrame(sc.QPSK, 1024, users=3)
    wave = frame.waveform()
    slot = frame.slots[0]
    assert slot.symbols == slot.data_symbols + 1  # one header symbol
    assert frame.slot_samples == 320 + 80 * slot.symbols
    assert wave.size == frame.samples == 3 * frame.slot_samples
    # Every slot starts with the same preamble and carries its own payload.
    for user in (1, 2, 3):
        start = frame.slot_start(user)
        assert np.allclose(wave[start : start + 320], ofdm.PREAMBLE, atol=1e-6)
    assert not np.array_equal(frame.slots[0].message, frame.slots[1].message)


def test_plain_ofdm_frame_has_no_header():
    assert ofdm.OfdmFrame(sc.QPSK, 1024).header_symbols == 0
    with pytest.raises(ValueError):
        ofdm.OfdmFrame(sc.QPSK, 1024, user=256)


@pytest.mark.parametrize("user", [1, 2, 7, 255])
def test_header_is_read_back(user):
    wave = ofdm.OfdmFrame(sc.QAM16, 256, user=user).waveform().astype(np.complex128)
    assert ofdm.read_header(wave, 0) == user


# ---- receiver -------------------------------------------------------------


@by_mod
@pytest.mark.parametrize("user", [1, 2])
def test_each_user_decodes_its_own_slot(mod, user):
    frame = tdma.TdmaFrame(mod, 1024)
    results = receive(frame, user, np.random.default_rng(user), snr_db=30, cfo_hz=4000)
    assert values(results, "frame_ok").all() and values(results, "header_ok").all()
    assert values(results, "user") == pytest.approx(user)
    assert values(results, "ber_coded").max() == 0
    # The user gets its payload once per superframe, not once per slot.
    assert values(results, "throughput_bps") == pytest.approx(1024 * FS / frame.samples)


def test_three_users_from_any_capture_position():
    frame = tdma.TdmaFrame(sc.QPSK, 512, users=3)
    rng = np.random.default_rng(3)
    for user in (1, 2, 3):
        assert values(receive(frame, user, rng, captures=6, snr_db=20), "frame_ok").all()


def test_users_with_different_channels_are_independent():
    # Downlink: each receiver sees the whole superframe through its own channel.
    frame = tdma.TdmaFrame(sc.QAM16, 1024)
    rng = np.random.default_rng(4)
    near = receive(frame, 1, rng, snr_db=22)
    far = receive(frame, 2, rng, snr_db=3)
    assert values(near, "frame_ok").all()
    assert not values(far, "frame_ok").any()


def test_header_is_more_robust_than_the_payload():
    frame = tdma.TdmaFrame(sc.QAM16, 1024)
    results = receive(frame, 2, np.random.default_rng(5), captures=12, snr_db=4)
    header = np.nan_to_num(values(results, "header_ok"))
    assert header.mean() > 0.8
    assert np.nan_to_num(values(results, "frame_ok")).mean() < header.mean()


def test_carrier_and_clock_offset_and_dc():
    frame = tdma.TdmaFrame(sc.QAM16, 1024)
    results = receive(frame, 2, np.random.default_rng(6), snr_db=25, cfo_hz=-30_000,
                      clock_ppm=20, dc=80 - 40j)
    assert values(results, "frame_ok").all()
    assert values(results, "cfo_hz") == pytest.approx(-30_000, abs=60)


def test_noise_is_never_a_slot():
    frame = tdma.TdmaFrame(sc.QPSK, 1024)
    rng = np.random.default_rng(7)
    for _ in range(30):
        noise = rng.normal(size=frame.capture_samples) + 1j * rng.normal(size=frame.capture_samples)
        result = tdma.analyze(frame, noise, FS, 1)
        assert np.isnan(result["frame_ok"]) and np.isnan(result["snr_db"])


def test_short_or_bad_captures():
    frame = tdma.TdmaFrame(sc.QPSK, 1024)
    assert np.isnan(tdma.analyze(frame, np.zeros(100, complex), FS, 1)["frame_ok"])
    assert np.isnan(tdma.analyze(frame, np.array([np.nan]), FS, 1)["power_db"])
    with pytest.raises(ValueError):
        tdma.analyze(frame, np.zeros(100, complex), FS, 3)


# ---- integration ----------------------------------------------------------


@pytest.mark.parametrize("name", ["TDMA-QPSK", "TDMA-16QAM"])
def test_mode_validation(name):
    rf = {"sample_rate_hz": FS, "samples_per_frame": 4096, "data_bits": 1024}
    mode = get_mode(name)
    mode.validate(rf)
    assert mode.multiuser and mode.controls == "ofdm"
    assert mode.capture_samples(rf) == tdma.TdmaFrame(mode_mod(name), 1024).capture_samples
    for bad in ({"data_bits": 1001}, {"users": 0}, {"users": 9}):
        with pytest.raises(ValueError):
            mode.validate({**rf, **bad})


def mode_mod(name):
    return sc.QPSK if name.endswith("QPSK") else sc.QAM16


def test_group_users_from_config_or_position():
    assert group_users({"A": {}, "B": {"user": 1}, "C": None}) == {"A": 1, "B": 1, "C": 3}
    assert with_users({"A": ["u"], "B": ["v"]}, {"B": {"user": 1}}) == {
        "A": {"radio_ids": ["u"]}, "B": {"radio_ids": ["v"], "user": 1}}
    with pytest.raises(ValueError):
        group_users({"A": {"user": 0}})


def test_each_group_receives_as_its_user():
    rf = {"sample_rate_hz": FS, "samples_per_frame": 4096, "data_bits": 1024}
    frame = tdma.TdmaFrame(sc.QPSK, 1024)
    rng = np.random.default_rng(8)
    radios = {}
    for uri in ("a", "b"):
        radios[uri] = Mock()
        radios[uri].read_samples.return_value = Channel(snr_db=20).receive(
            frame.waveform(), frame.capture_samples, FS, rng)
    groups = {"A": {"radio_ids": ["a"], "user": 2}, "B": {"radio_ids": ["b"], "user": 1}}
    result = acquire_once(groups, radios, "TDMA-QPSK", rf)
    payload = json.loads(json.dumps(_result_to_json(result, {}), allow_nan=False))
    a = payload["groups"]["A"]["radios"][0]
    b = payload["groups"]["B"]["radios"][0]
    assert (a["user"], b["user"]) == (2, 1)
    assert a["frame_ok"] == b["frame_ok"] == a["header_ok"] == 1


def _late_preamble_capture(wave, period, size, late, rng):
    """Capture whose last preamble starts `late` samples after the last
    position where a whole period fits. Earlier samples get more noise, so
    that late preamble has the strongest detection metric."""
    tiled = np.tile(wave.astype(np.complex128), 6)
    begin = 4 * period - (size - period) - late
    noise = np.where(np.arange(size) < size - period - 200, 20.0, 1.0)
    return 100 * tiled[begin : begin + size] + noise * (
        rng.normal(size=size) + 1j * rng.normal(size=size))


@pytest.mark.parametrize("late", [1, 4, 8])
def test_preamble_just_after_the_last_usable_start(late):
    # The receiver must fall back to an earlier, complete preamble.
    rng = np.random.default_rng(late)
    frame = tdma.TdmaFrame(sc.QAM16, 2048)
    iq = _late_preamble_capture(frame.waveform(), frame.slot_samples, frame.capture_samples,
                                late, rng)
    for user in (1, 2):
        assert tdma.analyze(frame, iq, FS, user)["frame_ok"] == 1
    plain = ofdm.OfdmFrame(sc.QAM16, 2048)
    iq = _late_preamble_capture(plain.waveform(), plain.samples, 2 * plain.samples + 16, late, rng)
    assert ofdm.analyze(plain, iq, FS)["frame_ok"] == 1


# ---- constellation for the dashboard -----------------------------------------


@pytest.mark.parametrize("name", ["BPSK", "QPSK", "16QAM", "OFDM-16QAM", "TDMA-QPSK"])
def test_constellation_points_and_evm(name):
    rf = {"sample_rate_hz": FS, "samples_per_frame": 4096, "data_bits": 1024, "sps": 4}
    mode = get_mode(name)
    iq = Channel(snr_db=25).receive(
        mode.build_waveform(rf), mode.capture_samples(rf), FS, np.random.default_rng(9))
    result = mode.measure(iq, rf, 1)
    points = np.array(result["constellation"])
    assert points.shape[1] == 2 and 16 <= len(points) <= 256
    ideal = {"BPSK": sc.BPSK, "QPSK": sc.QPSK}.get(name.split("-")[-1], sc.QAM16).constellation
    distance = np.abs((points[:, 0] + 1j * points[:, 1])[:, None] - ideal[None, :]).min(axis=1)
    assert np.median(distance) < 0.15  # equalized: on the ideal grid
    # EVM and data-aided SNR describe the same error.
    assert result["evm_pct"] == pytest.approx(100 * 10 ** (-result["snr_db"] / 20), rel=0.35)


def test_constellation_stays_out_of_session_logs(tmp_path):
    from pluto_monitor.services.session_log import SessionLog

    log = SessionLog(tmp_path)
    log.start({"mode": "QPSK"}, {})
    log.record({"groups": {"A": {"radios": [{"snr_db": 10, "constellation": [[1, 0]]}]}}})
    log.end()
    text = (tmp_path / f"session_{log.session_id}.jsonl").read_text()
    assert "constellation" not in text and '"snr_db": 10' in text


# ---- silence after each frame (gap_us) --------------------------------------------


@pytest.mark.parametrize("name", ["OFDM-16QAM", "TDMA-QPSK"])
def test_gap_after_frame_still_decodes(name):
    rf = {"sample_rate_hz": FS, "samples_per_frame": 4096, "data_bits": 1024, "gap_us": 700}
    mode = get_mode(name)
    mode.validate(rf)
    wave = mode.build_waveform(rf)
    gap = 1400  # 700 us at 2 MS/s
    assert np.all(wave[-gap:] == 0) and np.any(wave[-gap - 1] != 0)
    plain = mode.build_waveform({**rf, "gap_us": 0})
    assert wave.size == plain.size + gap
    assert mode.capture_samples(rf) > mode.capture_samples({**rf, "gap_us": 0})
    rng = np.random.default_rng(10)
    for user in ((1, 2) if mode.multiuser else (1,)):
        for _ in range(8):  # random capture positions, also starting inside the gap
            iq = Channel(snr_db=25, cfo_hz=3000).receive(wave, mode.capture_samples(rf), FS, rng)
            result = mode.measure(iq, rf, user)
            assert result["frame_ok"] == 1
            # The user gets its payload once per period, gap included.
            assert result["throughput_bps"] == pytest.approx(1024 * FS / wave.size)


def test_gap_limits():
    rf = {"sample_rate_hz": FS, "samples_per_frame": 4096, "data_bits": 1024}
    for bad in (-1, 100_001):
        with pytest.raises(ValueError):
            get_mode("OFDM-QPSK").validate({**rf, "gap_us": bad})
    with pytest.raises(ValueError):
        tdma.TdmaFrame(sc.QPSK, 1024, gap_samples=-5)
