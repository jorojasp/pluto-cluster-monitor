"""Simulate the OFDMA downlink over SNR and compare it with TDMA, without any radio.

Both techniques carry the same payload per user (same bits, code and CRC) at the
same total transmit power. Each user receives the whole signal through its own
AWGN channel; user 1 is swept over SNR and every further user is --gap dB
weaker (a farther receiver). Writes per-user BLER and throughput, sum rate and
minimum-user throughput of both techniques to a CSV file and a plot.
Usage: python scripts/simulate_ofdma.py [--frames 30] [--gap 0] [--users 2] [--allocation blocks]
"""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from pluto_monitor.dsp import ofdm, ofdma, tdma
from pluto_monitor.dsp import single_carrier as sc
from pluto_monitor.dsp.channel import Channel

SNRS_DB = np.arange(0, 25, 2.0)
TECHNIQUES = {"TDMA": "#2a78d6", "OFDMA": "#eb6834"}
INK, INK2, GRID, BG = "#0b0b0b", "#52514e", "#e1e0d9", "#fcfcfb"


def build(technique: str, mod, args):
    if technique == "TDMA":
        frame = tdma.TdmaFrame(mod, args.bits, args.users)
        return frame, lambda iq, user: tdma.analyze(frame, iq, args.rate, user)
    frame = ofdma.OfdmaFrame(mod, args.bits, args.users, args.allocation)
    return frame, lambda iq, user: ofdma.analyze(frame, iq, args.rate, user)


def simulate(technique: str, mod, snr_db: float, args, rng) -> dict:
    frame, analyze = build(technique, mod, args)
    wave = frame.waveform()
    row = {"technique": technique, "modulation": mod.name, "snr_user1_db": snr_db,
           "frame_samples": frame.samples}
    rates = []
    for user in range(1, args.users + 1):
        snr = snr_db - (user - 1) * args.gap
        channel = Channel(snr_db=snr, cfo_hz=args.cfo)
        runs = [analyze(channel.receive(wave, frame.capture_samples, args.rate, rng), user)
                for _ in range(args.frames)]
        # An undetected frame counts as lost.
        column = lambda key: np.nan_to_num(np.array([run[key] for run in runs], dtype=float))
        rate = column("throughput_bps").mean()
        rates.append(rate)
        row.update({f"u{user}_snr_db": snr, f"u{user}_bler": 1 - column("frame_ok").mean(),
                    f"u{user}_throughput_bps": rate})
    row["sum_rate_bps"] = float(np.sum(rates))
    row["min_user_throughput_bps"] = float(np.min(rates))
    return row


def peak(technique: str, mod, args) -> float:
    """Sum rate without errors: all payload bits over the frame period."""
    frame, _ = build(technique, mod, args)
    return args.users * args.bits * args.rate / frame.samples


def plot(rows: list[dict], path: Path, args) -> None:
    mods = list(dict.fromkeys(row["modulation"] for row in rows))
    figure, axes = plt.subplots(2, len(mods), figsize=(11, 7.5), sharex=True, facecolor=BG)
    for column, name in enumerate(mods):
        mod = sc.QPSK if name == "QPSK" else sc.QAM16
        top, bottom = axes[0, column], axes[1, column]
        for technique, color in TECHNIQUES.items():
            chosen = [r for r in rows if r["modulation"] == name and r["technique"] == technique]
            snr = [r["snr_user1_db"] for r in chosen]
            top.plot(snr, [r["sum_rate_bps"] / 1e3 for r in chosen], "-o", color=color, markersize=4,
                     label=f"{technique} sum rate")
            top.plot(snr, [r["min_user_throughput_bps"] / 1e3 for r in chosen], "--", color=color,
                     linewidth=1.5, label=f"{technique} minimum user")
            top.axhline(peak(technique, mod, args) / 1e3, color=color, linestyle=":", linewidth=1)
            for user, style in zip(range(1, args.users + 1), ("-", "--", ":", "-.") * 2):
                bottom.plot(snr, [r[f"u{user}_bler"] for r in chosen], style, color=color,
                            linewidth=1.8, label=f"{technique} user {user}")
        top.set_title(f"{name}: TDMA vs OFDMA ({args.allocation})", color=INK, loc="left")
        top.set_ylabel("Throughput (kb/s)", color=INK2)
        bottom.set_ylabel("BLER (1 - CRC pass)", color=INK2)
        bottom.set_ylim(-0.03, 1.03)
        bottom.set_xlabel("SNR per sample of user 1 (dB)", color=INK2)
        for axis in (top, bottom):
            axis.set_facecolor(BG)
            axis.grid(True, color=GRID, linewidth=0.8)
            axis.tick_params(colors=INK2)
            for side in ("top", "right"):
                axis.spines[side].set_visible(False)
    for row_axes in axes:
        handles, labels = row_axes[0].get_legend_handles_labels()
        row_axes[-1].legend(handles, labels, frameon=False, fontsize=8, loc="best")
    gap = f", each further user {args.gap:g} dB weaker" if args.gap else ""
    figure.suptitle(f"Downlink, {args.users} users{gap}, AWGN ({args.frames} frames per point, "
                    f"{args.rate / 1e6:g} MS/s, {args.bits} bits per user, simulated). "
                    "Dotted: error-free sum rate", color=INK, fontsize=10)
    figure.tight_layout()
    figure.savefig(path, dpi=130)
    plt.close(figure)


def main() -> None:
    parser = argparse.ArgumentParser(description="Simulate OFDMA against TDMA over SNR")
    parser.add_argument("--frames", type=int, default=30, help="captures per user and SNR point")
    parser.add_argument("--bits", type=int, default=4096, help="payload bits per user and frame")
    parser.add_argument("--users", type=int, default=2)
    parser.add_argument("--gap", type=float, default=0.0, help="each further user is this many dB weaker")
    parser.add_argument("--allocation", choices=ofdma.ALLOCATIONS, default="blocks")
    parser.add_argument("--rate", type=float, default=1e6, help="sample rate (Hz)")
    parser.add_argument("--cfo", type=float, default=1000.0, help="carrier offset (Hz)")
    parser.add_argument("--out", type=Path, default=Path("data/exports"))
    args = parser.parse_args()

    rng = np.random.default_rng(1)
    rows = []
    for mod in (sc.QPSK, sc.QAM16):
        for technique in TECHNIQUES:
            for snr_db in SNRS_DB:
                row = simulate(technique, mod, float(snr_db), args, rng)
                rows.append(row)
                users = "  ".join(f"u{u} BLER {row[f'u{u}_bler']:.2f}" for u in range(1, args.users + 1))
                print(f"{technique:5s} {mod.name:6s} {snr_db:4.0f} dB  {users}  "
                      f"sum {row['sum_rate_bps'] / 1e3:7.1f} kb/s", flush=True)

    args.out.mkdir(parents=True, exist_ok=True)
    name = f"ofdma_vs_tdma_{args.users}users_gap{args.gap:g}dB_{args.allocation}"
    with (args.out / f"{name}.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    plot(rows, args.out / f"{name}.png", args)
    print(f"Saved {args.out / name}.csv and .png")


if __name__ == "__main__":
    main()
