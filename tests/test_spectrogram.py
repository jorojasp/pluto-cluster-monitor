"""Spectrogram script on a simulated recording (no radio)."""
import importlib.util
from pathlib import Path

import numpy as np
import pytest

from pluto_monitor.dsp.channel import Channel
from pluto_monitor.dsp.modes import get_mode
from pluto_monitor.services.iq_recorder import IqRecorder

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "plot_spectrogram.py"
spec = importlib.util.spec_from_file_location("plot_spectrogram", SCRIPT)
plot_spectrogram = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plot_spectrogram)


def record(tmp_path, name, snrs, gap_us):
    rf = {"center_frequency_hz": 2_482_000_000, "sample_rate_hz": 1_000_000,
          "samples_per_frame": 4096, "data_bits": 1024, "gap_us": gap_us}
    mode = get_mode(name)
    recorder = IqRecorder(tmp_path, {"app": {"mode": name}, "rf": rf})
    rng = np.random.default_rng(11)
    wave = mode.build_waveform(rf)
    for index, snr in enumerate(snrs):
        for _ in range(3):
            iq = Channel(snr_db=snr, cfo_hz=2000).receive(wave, 3 * mode.capture_samples(rf), 1e6, rng)
            recorder(0.0, "AB"[index], f"radio{index}", iq)
    return recorder.path


@pytest.mark.parametrize("name,gap_us", [("OFDM-16QAM", 1000), ("OFDM-QPSK", 0), ("TDMA-QPSK", 800)])
def test_every_packet_is_found_and_decoded(tmp_path, name, gap_us):
    config, radios = plot_spectrogram.load(record(tmp_path, name, [25], gap_us))
    out = tmp_path / "s.png"
    (packets,) = plot_spectrogram.plot(config, radios, None, out)
    assert out.stat().st_size > 10_000
    assert len(packets) >= 2 and all(p["ok"] for p in packets)
    starts = np.diff([p["start"] for p in packets])
    assert starts.min() > 300  # distinct packets, not the same one twice
    if name.startswith("TDMA"):
        assert {p["user"] for p in packets} == {1, 2}


def test_weak_radio_shows_failed_packets(tmp_path):
    config, radios = plot_spectrogram.load(record(tmp_path, "OFDM-16QAM", [25, 2], 1000))
    strong, weak = plot_spectrogram.plot(config, radios, 0, tmp_path / "s.png")
    assert all(p["ok"] for p in strong)
    assert not any(p["ok"] for p in weak)


def test_ofdma_frames_carry_every_user_at_the_same_start(tmp_path):
    config, radios = plot_spectrogram.load(record(tmp_path, "OFDMA-QPSK", [25], 1000))
    (packets,) = plot_spectrogram.plot(config, radios, None, tmp_path / "s.png")
    starts = sorted({p["start"] for p in packets})
    assert len(starts) >= 2 and np.diff(starts).min() > 300
    for start in starts:
        here = [p for p in packets if p["start"] == start]
        assert sorted(p["user"] for p in here) == [1, 2] and all(p["ok"] for p in here)
