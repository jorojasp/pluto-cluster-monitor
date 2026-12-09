"""TDMA downlink: one transmitter serves several users in turn.

The transmitter repeats a superframe of one OFDM slot per user. Each slot is a
complete coded OFDM frame (preamble, header with the user number, the user's
own payload), so every slot can be received on its own. A receiver finds any
slot, reads its header, jumps to its own slot from the known slot order and
decodes only that one.

A user's throughput is its payload over the whole superframe: the rate it
really gets while sharing the time with the others.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from typing import Any

import numpy as np

from pluto_monitor.dsp import ofdm
from pluto_monitor.dsp.single_carrier import Modulation

MAX_USERS = 8
# Search margin around the expected position of the user's own preamble.
MARGIN = 48


@dataclass(frozen=True, eq=False)
class TdmaFrame:
    """Superframe with one equal slot per user; users are numbered from 1.

    gap_samples of silence follow every superframe (0: superframes back to back).
    """

    modulation: Modulation
    data_bits: int
    users: int = 2
    gap_samples: int = 0

    def __post_init__(self) -> None:
        if not 1 <= self.users <= MAX_USERS:
            raise ValueError(f"users must be between 1 and {MAX_USERS}")
        if self.gap_samples < 0:
            raise ValueError("gap_samples must not be negative")

    @cached_property
    def slots(self) -> tuple[ofdm.OfdmFrame, ...]:
        return tuple(
            ofdm.OfdmFrame(self.modulation, self.data_bits, user=user)
            for user in range(1, self.users + 1)
        )

    @property
    def slot_samples(self) -> int:
        return self.slots[0].samples

    @property
    def samples(self) -> int:
        return self.users * self.slot_samples

    @property
    def period(self) -> int:
        """Samples from one superframe to the next, gap included."""
        return self.samples + self.gap_samples

    @property
    def capture_samples(self) -> int:
        """Any capture this long holds a complete slot of every user."""
        return self.period + self.slot_samples + 2 * MARGIN

    def slot_start(self, user: int) -> int:
        return (user - 1) * self.slot_samples

    def waveform(self) -> np.ndarray:
        gap = np.zeros(self.gap_samples, dtype=np.complex64)
        return np.concatenate([*(slot.waveform() for slot in self.slots), gap])


def _lost(total: float, user: int, header_ok: float) -> dict[str, Any]:
    result = ofdm.empty_result(total)
    result.update(user=float(user), header_ok=header_ok)
    if header_ok == 0.0:
        # A slot was found but could not be identified: the frame is lost.
        result.update(frame_ok=0.0, throughput_bps=0.0)
    return result


def analyze(
    frame: TdmaFrame, iq: np.ndarray, sample_rate_hz: float, user: int
) -> dict[str, Any]:
    """Receive the slot of `user`.

    Adds to the OFDM metrics `user` and `header_ok` (1 when the header of the
    decoded slot carries this user). Without any detected slot every metric is
    NaN; with a slot whose header fails, frame_ok and throughput are 0.
    """
    if not 1 <= user <= frame.users:
        raise ValueError(f"user must be between 1 and {frame.users}")
    total, centered = ofdm.prepare(iq)
    if centered is None:
        return _lost(total, user, float("nan"))
    slot = frame.slot_samples
    last_start = centered.size - slot
    found = ofdm.detect(centered, last_start)
    if found is None:
        return _lost(total, user, float("nan"))
    start, cfo = found
    seen = ofdm.read_header(ofdm.derotate(centered, cfo), start)
    if seen is None or not 1 <= seen <= frame.users:
        return _lost(total, user, 0.0)

    # Own preamble: same superframe position, wherever it fits in the capture.
    own = start + frame.slot_start(user) - frame.slot_start(seen)
    if own > last_start:
        own -= frame.period
    if own < 0:
        own += frame.period
    if not 0 <= own <= last_start:
        return _lost(total, user, float("nan"))

    # Timing and offset again on the own slot, which may have its own channel.
    low = max(own - MARGIN, 0)
    high = min(own + slot + MARGIN, centered.size)
    found = ofdm.detect(centered[low:high], high - low - slot)
    if found is None:
        return _lost(total, user, 0.0)
    start, cfo = low + found[0], found[1]
    corrected = ofdm.derotate(centered, cfo)
    if ofdm.read_header(corrected, start) != user:
        return _lost(total, user, 0.0)
    result = ofdm.demodulate(
        frame.slots[user - 1], corrected, start, cfo, total, sample_rate_hz,
        period_samples=frame.period,
    )
    result.update(user=float(user), header_ok=1.0)
    return result
