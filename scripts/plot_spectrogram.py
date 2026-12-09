"""Spectrogram of recorded OFDM/TDMA captures: how the signal fills the subcarriers
over time, and whether each packet in the capture arrived (CRC).

Needs raw captures: set runtime.save_iq: true, run the session, then
    python scripts/plot_spectrogram.py                 # newest recording in data/raw
    python scripts/plot_spectrogram.py data/raw/iq_20261205-101500 --capture 40
One row per receiving radio. The FFT window is 64 samples, so every frequency bin is
one OFDM subcarrier. Every complete packet (OFDM or OFDMA frame, or TDMA slot with its user)
is decoded on its own and marked with its CRC result. Use rf.gap_us (e.g. 1000) so
that packets are separated by silence; without a gap they follow back to back.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.colors import LinearSegmentedColormap
from scipy.signal import spectrogram

from pluto_monitor.dsp import ofdm
from pluto_monitor.dsp.modes import gap_samples, get_mode

MARGIN = 48
STATE = {True: "CRC pass", False: "CRC fail", None: "not detected"}
INK, INK2, BG, PASS, FAIL, LOST = "#0b0b0b", "#52514e", "#fcfcfb", "#1baf7a", "#eb6834", "#898781"
# Sequential blue ramp, light (weak) to dark (strong).
CMAP = LinearSegmentedColormap.from_list(
    "blue", ["#fcfcfb", "#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"])


def _decode_at(frame, centered, guess):
    """Refine timing around a predicted preamble and decode that frame (or None)."""
    lo, hi = max(guess - MARGIN, 0), min(guess + frame.samples + MARGIN, centered.size)
    found = ofdm.detect(centered[lo:hi], hi - lo - frame.samples)
    if found is None:
        return None, None
    start, cfo = lo + found[0], found[1]
    corrected = ofdm.derotate(centered, cfo)
    return start, (corrected, cfo)


def find_packets(mode, rf: dict, iq: np.ndarray) -> list[dict]:
    """Every complete packet in the capture: start sample, user (TDMA, OFDMA), CRC result.

    An OFDMA frame carries every user, so it gives one packet per user at the same start.
    """
    fs = float(rf["sample_rate_hz"])
    total, centered = ofdm.prepare(iq)
    if centered is None:
        return []
    frame = mode._frame(rf)
    tdma = hasattr(frame, "slots")
    shared = hasattr(frame, "shares")  # OFDMA
    slot = frame.slots[0] if tdma else frame
    period = frame.period if tdma or shared else frame.samples + gap_samples(rf)
    first = ofdm.detect(centered, centered.size - slot.samples)
    if first is None:
        return []
    if tdma:
        seen = ofdm.read_header(ofdm.derotate(centered, first[1]), first[0])
        if seen is None or not 1 <= seen <= frame.users:
            return []
        origin = first[0] - frame.slot_start(seen)
        offsets = [(u, frame.slot_start(u)) for u in range(1, frame.users + 1)]
    elif shared:
        origin, offsets = first[0], [(u, 0) for u in range(1, frame.users + 1)]
    else:
        origin, offsets = first[0], [(None, 0)]
    packets = []
    for k in range(-(origin // period) - 1, (centered.size - origin) // period + 1):
        for user, offset in offsets:
            guess = origin + k * period + offset
            if guess < 0 or guess + slot.samples > centered.size:
                continue
            start, decoded = _decode_at(slot, centered, guess)
            packet = {"start": guess, "user": user, "ok": None}
            if decoded is not None:
                corrected, cfo = decoded
                this = frame.slots[user - 1] if tdma else frame.share(user) if shared else frame
                if tdma and ofdm.read_header(corrected, start) != user:
                    packet.update(start=start, ok=False)
                else:
                    result = ofdm.demodulate(this, corrected, start, cfo, total, fs, period)
                    packet.update(start=start, ok=bool(result["frame_ok"] == 1),
                                  snr_db=result["snr_db"])
            packets.append(packet)
    return sorted(packets, key=lambda p: p["start"])


def load(directory: Path) -> tuple[dict, dict[str, list[dict]]]:
    config = json.loads((directory / "config.json").read_text(encoding="utf-8"))
    radios: dict[str, list[dict]] = {}
    for path in sorted(directory.glob("capture_*.npz")):
        with np.load(path) as data:
            radios.setdefault(f"{data['group']} {str(data['radio_id'])}", []).append(
                {"iq": data["iq"], "file": path.name, "timestamp": float(data["timestamp"])})
    return config, radios


def plot(config: dict, radios: dict[str, list[dict]], capture: int | None, out: Path,
         note: str = "") -> list[list[dict]]:
    mode = get_mode(config["app"]["mode"])
    rf = config["rf"]
    if mode.controls != "ofdm":
        raise SystemExit(f"{mode.name} is not an OFDM, TDMA or OFDMA mode")
    fs = float(rf["sample_rate_hz"])
    spacing = fs / ofdm.N_FFT
    figure, axes = plt.subplots(len(radios), 1, figsize=(11, 3.4 * len(radios) + 0.6),
                                squeeze=False, facecolor=BG)
    found = []
    for axis, (name, captures) in zip(axes[:, 0], radios.items()):
        index = len(captures) // 2 if capture is None else min(capture, len(captures) - 1)
        chosen = captures[index]
        iq = chosen["iq"].astype(np.complex128)
        f, t, power = spectrogram(iq - iq.mean(), fs, window="hann", nperseg=ofdm.N_FFT,
                                  noverlap=ofdm.N_FFT * 3 // 4, return_onesided=False,
                                  detrend=False, scaling="spectrum")
        f, power = np.fft.fftshift(f), np.fft.fftshift(power, axes=0)
        db = 10 * np.log10(power + 1e-20)
        top = np.percentile(db, 99.5)
        mesh = axis.pcolormesh(t * 1e3, f / spacing, db, cmap=CMAP, vmin=top - 40, vmax=top,
                               shading="nearest")
        packets = find_packets(mode, rf, iq)
        found.append(packets)
        # OFDMA: the packets of all users share one frame start, so one marker per start.
        for start in sorted({p["start"] for p in packets}):
            here = [p for p in packets if p["start"] == start]
            x = start / fs * 1e3
            states = [p["ok"] for p in here]
            worst = None if None in states else all(states)
            color = {True: PASS, False: FAIL, None: LOST}[worst]
            axis.axvline(x, color=color, lw=1.6)
            text = ", ".join((f"user {p['user']}: " if p["user"] is not None else "") + STATE[p["ok"]] for p in here)
            axis.text(x, 33.5, text, rotation=0, fontsize=8, color=INK, ha="left", va="bottom",
                      bbox=dict(boxstyle="square,pad=0.15", fc=BG, ec=color, lw=1))
        axis.set_ylim(-32.5, 32)
        axis.set_yticks([-32, -26, -21, -7, 0, 7, 21, 26, 31])
        axis.set_ylabel(f"Subcarrier ({spacing / 1e3:g} kHz each)", color=INK2)
        axis.set_xlabel("Time in the capture (ms)", color=INK2)
        ok = sum(p["ok"] is True for p in packets)
        axis.set_title(f"{name}  ·  capture {index + 1} of {len(captures)} ({chosen['file']})  ·  "
                       f"{ok} of {len(packets)} complete packets with CRC pass",
                       loc="left", color=INK, fontsize=10, pad=18)
        axis.tick_params(colors=INK2)
        bar = figure.colorbar(mesh, ax=axis, pad=0.015)
        bar.set_label("Power per subcarrier (dB, IQ units)", color=INK2)
        bar.outline.set_visible(False)
    gap = int(rf.get("gap_us", 0))
    figure.suptitle(
        f"{mode.name} spectrogram, {rf['center_frequency_hz'] / 1e6:g} MHz, {fs / 1e6:g} MS/s, "
        f"gap {gap} µs after each {'superframe' if hasattr(mode._frame(rf), 'slots') else 'frame'}{note}",
        x=0.01, ha="left", color=INK)
    figure.tight_layout()
    out.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(out, dpi=150)
    plt.close(figure)
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("directory", nargs="?", type=Path,
                        help="recording folder data/raw/iq_<time> (default: newest)")
    parser.add_argument("--capture", type=int, help="capture number per radio, from 0 (default: middle)")
    parser.add_argument("--out", type=Path, help="PNG path (default: data/exports/spectrogram_<folder>.png)")
    args = parser.parse_args()
    directory = args.directory
    if directory is None:
        folders = sorted(Path("data/raw").glob("iq_*"))
        if not folders:
            sys.exit("No recordings in data/raw: set runtime.save_iq: true and run a session first")
        directory = folders[-1]
    config, radios = load(directory)
    if not radios:
        sys.exit(f"No captures in {directory}")
    suffix = "" if args.capture is None else f"_c{args.capture}"
    out = args.out or Path("data/exports") / f"spectrogram_{directory.name}{suffix}.png"
    found = plot(config, radios, args.capture, out)
    for name, packets in zip(radios, found):
        labels = [("user %d " % p["user"] if p["user"] else "") + STATE[p["ok"]] for p in packets]
        print(f"{name}: " + ", ".join(labels))
    print(f"Saved {out}")


if __name__ == "__main__":
    main()
