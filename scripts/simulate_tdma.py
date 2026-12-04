"""Simulate the TDMA downlink over SNR, without any radio.

Each user receives the whole superframe through its own AWGN channel. User 1
is swept over SNR; every further user is --gap dB weaker (a farther receiver).
Writes per-user BLER, header and throughput, sum rate and minimum-user
throughput to a CSV file and a plot.
Usage: python scripts/simulate_tdma.py [--frames 60] [--gap 6] [--users 2]
"""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from pluto_monitor.dsp import ofdm, tdma
from pluto_monitor.dsp import single_carrier as sc
from pluto_monitor.dsp.channel import Channel

SNRS_DB = np.arange(0, 27, 1.0)
USER_COLORS = ("#2a78d6", "#eb6834", "#1baf7a", "#9b59b6")


def simulate(mod, snr_db, args, rng) -> dict:
    frame = tdma.TdmaFrame(mod, args.bits, args.users)
    wave = frame.waveform()
    row = {"modulation": mod.name, "snr_user1_db": snr_db}
    rates = []
    for user in range(1, args.users + 1):
        channel = Channel(snr_db=snr_db - (user - 1) * args.gap, cfo_hz=args.cfo)
        runs = [
            tdma.analyze(frame, channel.receive(wave, frame.capture_samples, args.rate, rng),
                         args.rate, user)
            for _ in range(args.frames)
        ]

        def column(key: str) -> np.ndarray:
            # An undetected slot counts as lost.
            return np.nan_to_num(np.array([run[key] for run in runs], dtype=float))

        rate = column("throughput_bps").mean()
        rates.append(rate)
        row.update({
            f"u{user}_snr_db": snr_db - (user - 1) * args.gap,
            f"u{user}_bler": 1 - column("frame_ok").mean(),
            # Slot found and its header read; an undetected slot counts as 0.
            f"u{user}_header_ok": column("header_ok").mean(),
            f"u{user}_throughput_bps": rate,
        })
    row["sum_rate_bps"] = float(np.sum(rates))
    row["min_user_throughput_bps"] = float(np.min(rates))
    return row


def single_user_peak(mod, args) -> float:
    """Throughput of plain OFDM serving one user all the time, without errors."""
    return args.bits * args.rate / ofdm.OfdmFrame(mod, args.bits).samples


def plot(rows: list[dict], path: Path, args) -> None:
    mods = list(dict.fromkeys(row["modulation"] for row in rows))
    figure, axes = plt.subplots(2, len(mods), figsize=(11, 7.5), sharex=True, facecolor="#fcfcfb")
    for column, mod in enumerate(mods):
        chosen = [row for row in rows if row["modulation"] == mod]
        snr = [row["snr_user1_db"] for row in chosen]
        top, bottom = axes[0, column], axes[1, column]
        for user in range(1, args.users + 1):
            color = USER_COLORS[(user - 1) % len(USER_COLORS)]
            label = f"User {user}" + (f" ({(user - 1) * args.gap:g} dB weaker)" if user > 1 and args.gap else "")
            top.plot(snr, [r[f"u{user}_throughput_bps"] / 1e3 for r in chosen], "-o", color=color,
                     markersize=4, linewidth=2, label=label)
            bottom.plot(snr, [r[f"u{user}_bler"] for r in chosen], "-o", color=color,
                        markersize=4, linewidth=2, label=f"User {user} BLER")
            bottom.plot(snr, [1 - r[f"u{user}_header_ok"] for r in chosen], ":", color=color,
                        linewidth=1.5, label=f"User {user} slot not identified")
        top.plot(snr, [r["sum_rate_bps"] / 1e3 for r in chosen], "-", color="#0b0b0b",
                 linewidth=2, label="Sum rate")
        top.plot(snr, [r["min_user_throughput_bps"] / 1e3 for r in chosen], "--", color="#52514e",
                 linewidth=1.5, label="Minimum user")
        sizes = sc.QPSK if mod == "QPSK" else sc.QAM16
        top.axhline(single_user_peak(sizes, args) / 1e3, color="#898781", linestyle="-.",
                    linewidth=1, label="One user, plain OFDM (no errors)")
        top.set_title(f"TDMA-{mod}", color="#0b0b0b")
        top.set_ylabel("Throughput (kb/s)", color="#52514e")
        bottom.set_ylabel("Rate", color="#52514e")
        bottom.set_ylim(-0.03, 1.03)
        bottom.set_xlabel("SNR per sample of user 1 (dB)", color="#52514e")
        for axis in (top, bottom):
            axis.set_facecolor("#fcfcfb")
            axis.grid(True, color="#e1e0d9", linewidth=0.8)
            axis.tick_params(colors="#52514e")
            for side in ("top", "right"):
                axis.spines[side].set_visible(False)
    for row_axes in axes:
        handles, labels = row_axes[0].get_legend_handles_labels()
        row_axes[-1].legend(handles, labels, frameon=False, fontsize=8, loc="best")
    figure.suptitle(
        f"TDMA downlink, {args.users} users, AWGN ({args.frames} frames per point, "
        f"{args.rate / 1e6:g} MS/s, simulated)", color="#0b0b0b")
    figure.tight_layout()
    figure.savefig(path, dpi=130)
    plt.close(figure)


def main() -> None:
    parser = argparse.ArgumentParser(description="Simulate the TDMA downlink over SNR")
    parser.add_argument("--frames", type=int, default=60, help="captures per user and SNR point")
    parser.add_argument("--bits", type=int, default=2048, help="payload bits per user and slot")
    parser.add_argument("--users", type=int, default=2)
    parser.add_argument("--gap", type=float, default=0.0, help="each further user is this many dB weaker")
    parser.add_argument("--rate", type=float, default=2e6, help="sample rate (Hz)")
    parser.add_argument("--cfo", type=float, default=2000.0, help="carrier offset (Hz)")
    parser.add_argument("--out", type=Path, default=Path("data/exports"))
    args = parser.parse_args()

    rng = np.random.default_rng(1)
    rows = []
    for mod in (sc.QPSK, sc.QAM16):
        for snr_db in SNRS_DB:
            row = simulate(mod, float(snr_db), args, rng)
            rows.append(row)
            users = "  ".join(
                f"u{u} BLER {row[f'u{u}_bler']:.2f} {row[f'u{u}_throughput_bps'] / 1e3:6.1f} kb/s"
                for u in range(1, args.users + 1))
            print(f"{mod.name:6s} {snr_db:4.0f} dB  {users}  sum {row['sum_rate_bps'] / 1e3:6.1f} kb/s",
                  flush=True)

    args.out.mkdir(parents=True, exist_ok=True)
    name = f"tdma_{args.users}users_gap{args.gap:g}dB"
    with (args.out / f"{name}.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    plot(rows, args.out / f"{name}.png", args)
    print(f"Saved {args.out / name}.csv and .png")


if __name__ == "__main__":
    main()
