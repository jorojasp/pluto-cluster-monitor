from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np

from pluto_monitor.dsp.modes import get_mode
from pluto_monitor.hardware.receiver import PlutoReceiver
from pluto_monitor.services.clustering import GroupSummary, summarize_group

# Scalar metrics sent to the dashboard and the session logs.
REPORTED = (
    "power_db", "snr_db", "noise_db", "ber", "ber_coded", "frame_ok", "throughput_bps",
    "cfo_hz", "tone_frequency_hz", "adc_peak", "user", "header_ok", "evm_pct",
)
# Per-subcarrier metrics of OFDM modes (channel state information).
REPORTED_LISTS = ("csi_db", "csi_phase", "snr_per_subcarrier_db", "constellation")

# Called with (timestamp, group, radio_id, iq) for every capture.
IqSink = Callable[[float, str, str, np.ndarray], None]


@dataclass
class AcquisitionResult:
    timestamp: float
    group_powers: dict[str, dict[str, float]]
    group_snrs: dict[str, dict[str, float]]
    group_summaries: dict[str, GroupSummary]
    strongest_group: str
    group_mean_power_db: dict[str, float]
    group_mean_noise_db: dict[str, float]
    # Full metrics of each radio: group -> radio_id -> metric name -> value.
    group_metrics: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)


def group_users(groups_config: dict[str, dict]) -> dict[str, int]:
    """User number of each group: its `user` key, otherwise its position from 1.

    In multiple-access modes every radio of a group receives as that user.
    """
    users = {}
    for position, (name, data) in enumerate(groups_config.items(), start=1):
        user = int((data or {}).get("user", position))
        if user < 1:
            raise ValueError(f"group {name}: user must be >= 1")
        users[name] = user
    return users


def with_users(
    radio_ids: dict[str, list[str]], groups_config: dict[str, dict] | None
) -> dict[str, dict]:
    """acquire_once groups, with the `user` numbers set in the configuration."""
    groups_config = groups_config or {}
    result = {}
    for name, ids in radio_ids.items():
        entry: dict[str, Any] = {"radio_ids": ids}
        if "user" in (groups_config.get(name) or {}):
            entry["user"] = int(groups_config[name]["user"])
        result[name] = entry
    return result


def _mean_db(values: list[float]) -> float:
    """Average linear powers, ignoring NaN, and convert to dB."""
    valid = [value for value in values if not np.isnan(value)]
    if not valid:
        return float("nan")
    return float(10.0 * np.log10(np.mean(valid) + 1e-12))


def acquire_once(
    groups: dict[str, dict],
    receivers: dict[str, PlutoReceiver],
    mode: str,
    rf_config: dict,
    iq_sink: IqSink | None = None,
) -> AcquisitionResult:
    """Capture and measure every radio once. Radios are read one after another.

    Each group may give its `user` number; otherwise its position counts.
    """
    selected = get_mode(mode)
    timestamp = time.time()
    metrics: dict[str, dict[str, dict[str, Any]]] = {}

    users = group_users(groups)
    for group_name, group_data in groups.items():
        metrics[group_name] = {}
        for radio_id in group_data["radio_ids"]:
            iq = receivers[radio_id].read_samples()
            if iq_sink is not None:
                iq_sink(timestamp, group_name, radio_id, iq)
            measured = selected.measure(iq, rf_config, users[group_name])
            # Largest I or Q code (full scale 2048): a few codes means the RX
            # gain is too low, values near full scale mean saturation.
            measured["adc_peak"] = float(max(np.abs(iq.real).max(), np.abs(iq.imag).max()))
            metrics[group_name][radio_id] = measured

    powers = {
        group: {radio: m["power_db"] for radio, m in radios.items()}
        for group, radios in metrics.items()
    }
    summaries = {group: summarize_group(power_map) for group, power_map in powers.items()}
    valid_groups = [g for g, s in summaries.items() if not np.isnan(s.strongest_db)]
    strongest_group = (
        max(valid_groups, key=lambda g: summaries[g].strongest_db) if valid_groups else "---"
    )

    return AcquisitionResult(
        timestamp=timestamp,
        group_powers=powers,
        group_snrs={
            group: {radio: m["snr_db"] for radio, m in radios.items()}
            for group, radios in metrics.items()
        },
        group_summaries=summaries,
        strongest_group=strongest_group,
        group_mean_power_db={
            group: _mean_db([m["signal_power"] for m in radios.values()])
            for group, radios in metrics.items()
        },
        group_mean_noise_db={
            group: _mean_db([m["noise_power"] for m in radios.values()])
            for group, radios in metrics.items()
        },
        group_metrics=metrics,
    )
