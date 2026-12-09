"""Registry of transmission modes.

A mode knows how to build its cyclic TX waveform, how many samples a receiver
must capture, and how to measure a capture. The rest of the application only
uses this interface, so a new mode is added here and nowhere else.

measure() receives the user number of the receiving group (from 1). Only
multiple-access modes use it; the others receive the same signal everywhere.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Protocol

import numpy as np

from pluto_monitor.dsp import ofdm, ofdma, single_carrier, tdma
from pluto_monitor.dsp.sinewave import build_tone, compute_sinewave_detailed_metrics


class Mode(Protocol):
    name: str
    # Interface control group shown for this mode: "tone", "digital" or "ofdm".
    controls: str
    # Multiple-access modes serve several users with different data.
    multiuser: bool

    def validate(self, rf: dict[str, Any]) -> None: ...
    def build_waveform(self, rf: dict[str, Any]) -> np.ndarray: ...
    def capture_samples(self, rf: dict[str, Any]) -> int: ...
    def measure(self, iq: np.ndarray, rf: dict[str, Any], user: int = 1) -> dict[str, Any]: ...


@dataclass(frozen=True)
class SineWaveMode:
    name: str = "SineWave"
    controls: str = "tone"
    multiuser: bool = False

    def validate(self, rf: dict[str, Any]) -> None:
        if abs(float(rf["tone_frequency_hz"])) >= float(rf["sample_rate_hz"]) / 2:
            raise ValueError("tone_frequency_hz must be below half the sample rate")

    def build_waveform(self, rf: dict[str, Any]) -> np.ndarray:
        return build_tone(
            float(rf["tone_frequency_hz"]),
            float(rf["sample_rate_hz"]),
            int(rf["samples_per_frame"]),
        )

    def capture_samples(self, rf: dict[str, Any]) -> int:
        return int(rf["samples_per_frame"])

    def measure(self, iq: np.ndarray, rf: dict[str, Any], user: int = 1) -> dict[str, float]:
        return compute_sinewave_detailed_metrics(
            iq,
            sample_rate_hz=float(rf["sample_rate_hz"]),
            tone_frequency_hz=float(rf["tone_frequency_hz"]),
        )


@dataclass(frozen=True)
class SingleCarrierMode:
    modulation: single_carrier.Modulation
    controls: str = "digital"
    multiuser: bool = False

    @property
    def name(self) -> str:
        return self.modulation.name

    def validate(self, rf: dict[str, Any]) -> None:
        if int(rf["sps"]) < 2:
            raise ValueError("sps must be >= 2 for digital modes")
        single_carrier.frame_samples(self.modulation, int(rf["data_bits"]), int(rf["sps"]))

    def build_waveform(self, rf: dict[str, Any]) -> np.ndarray:
        return single_carrier.build_waveform(
            self.modulation, int(rf["data_bits"]), int(rf["sps"])
        )[0]

    def capture_samples(self, rf: dict[str, Any]) -> int:
        # Two frames always contain a complete one, wherever the capture starts.
        frame = single_carrier.frame_samples(
            self.modulation, int(rf["data_bits"]), int(rf["sps"])
        )
        return max(int(rf["samples_per_frame"]), 2 * frame + 16)

    def measure(self, iq: np.ndarray, rf: dict[str, Any], user: int = 1) -> dict[str, float]:
        return single_carrier.analyze(
            self.modulation,
            iq,
            float(rf["sample_rate_hz"]),
            int(rf["data_bits"]),
            int(rf["sps"]),
        )


# Viterbi decoding time grows with the payload.
MAX_OFDM_BITS = 16_384


# Longest silence after a frame (OFDM) or superframe (TDMA), in microseconds.
MAX_GAP_US = 100_000


def gap_samples(rf: dict[str, Any]) -> int:
    """Silence the transmitter adds after each frame: rf["gap_us"] (default 0)."""
    return round(int(rf.get("gap_us", 0)) * float(rf["sample_rate_hz"]) / 1e6)


@lru_cache(maxsize=8)
def ofdm_frame(modulation: single_carrier.Modulation, data_bits: int) -> ofdm.OfdmFrame:
    return ofdm.OfdmFrame(modulation, data_bits)


@dataclass(frozen=True)
class OfdmMode:
    modulation: single_carrier.Modulation
    controls: str = "ofdm"
    multiuser: bool = False

    @property
    def name(self) -> str:
        return f"OFDM-{self.modulation.name}"

    def _frame(self, rf: dict[str, Any]) -> ofdm.OfdmFrame:
        return ofdm_frame(self.modulation, int(rf["data_bits"]))

    def validate(self, rf: dict[str, Any]) -> None:
        _validate_ofdm_bits(rf)

    def build_waveform(self, rf: dict[str, Any]) -> np.ndarray:
        gap = np.zeros(gap_samples(rf), dtype=np.complex64)
        return np.concatenate([self._frame(rf).waveform(), gap])

    def capture_samples(self, rf: dict[str, Any]) -> int:
        period = self._frame(rf).samples + gap_samples(rf)
        return max(int(rf["samples_per_frame"]), 2 * period + 16)

    def measure(self, iq: np.ndarray, rf: dict[str, Any], user: int = 1) -> dict[str, Any]:
        frame = self._frame(rf)
        return ofdm.analyze(
            frame, iq, float(rf["sample_rate_hz"]), frame.samples + gap_samples(rf)
        )


def _validate_ofdm_bits(rf: dict[str, Any]) -> None:
    bits = int(rf["data_bits"])
    if bits % 8 or not 8 <= bits <= MAX_OFDM_BITS:
        raise ValueError(f"data_bits must be a multiple of 8 up to {MAX_OFDM_BITS} for OFDM")
    if not 0 <= int(rf.get("gap_us", 0)) <= MAX_GAP_US:
        raise ValueError(f"gap_us must be between 0 and {MAX_GAP_US}")


DEFAULT_USERS = 2


@lru_cache(maxsize=8)
def tdma_frame(
    modulation: single_carrier.Modulation, data_bits: int, users: int, gap: int = 0
) -> tdma.TdmaFrame:
    return tdma.TdmaFrame(modulation, data_bits, users, gap)


@dataclass(frozen=True)
class TdmaMode:
    """Downlink TDMA: one OFDM slot per user, rf["users"] users (default 2)."""

    modulation: single_carrier.Modulation
    controls: str = "ofdm"
    multiuser: bool = True

    @property
    def name(self) -> str:
        return f"TDMA-{self.modulation.name}"

    def _frame(self, rf: dict[str, Any]) -> tdma.TdmaFrame:
        users = int(rf.get("users", DEFAULT_USERS))
        return tdma_frame(self.modulation, int(rf["data_bits"]), users, gap_samples(rf))

    def validate(self, rf: dict[str, Any]) -> None:
        _validate_ofdm_bits(rf)
        users = int(rf.get("users", DEFAULT_USERS))
        if not 1 <= users <= tdma.MAX_USERS:
            raise ValueError(f"users must be between 1 and {tdma.MAX_USERS} for TDMA")

    def build_waveform(self, rf: dict[str, Any]) -> np.ndarray:
        return self._frame(rf).waveform()

    def capture_samples(self, rf: dict[str, Any]) -> int:
        return max(int(rf["samples_per_frame"]), self._frame(rf).capture_samples)

    def measure(self, iq: np.ndarray, rf: dict[str, Any], user: int = 1) -> dict[str, Any]:
        return tdma.analyze(self._frame(rf), iq, float(rf["sample_rate_hz"]), user)


@lru_cache(maxsize=8)
def ofdma_frame(
    modulation: single_carrier.Modulation, data_bits: int, users: int, gap: int = 0
) -> ofdma.OfdmaFrame:
    return ofdma.OfdmaFrame(modulation, data_bits, users, "blocks", gap)


@dataclass(frozen=True)
class OfdmaMode:
    """Downlink OFDMA: each of rf["users"] users (default 2) gets an equal block of subcarriers."""

    modulation: single_carrier.Modulation
    controls: str = "ofdm"
    multiuser: bool = True

    @property
    def name(self) -> str:
        return f"OFDMA-{self.modulation.name}"

    def _frame(self, rf: dict[str, Any]) -> ofdma.OfdmaFrame:
        users = int(rf.get("users", DEFAULT_USERS))
        return ofdma_frame(self.modulation, int(rf["data_bits"]), users, gap_samples(rf))

    def validate(self, rf: dict[str, Any]) -> None:
        _validate_ofdm_bits(rf)
        ofdma.allocate(int(rf.get("users", DEFAULT_USERS)))

    def build_waveform(self, rf: dict[str, Any]) -> np.ndarray:
        return self._frame(rf).waveform()

    def capture_samples(self, rf: dict[str, Any]) -> int:
        return max(int(rf["samples_per_frame"]), self._frame(rf).capture_samples)

    def measure(self, iq: np.ndarray, rf: dict[str, Any], user: int = 1) -> dict[str, Any]:
        return ofdma.analyze(self._frame(rf), iq, float(rf["sample_rate_hz"]), user)


MODES: dict[str, Mode] = {
    mode.name: mode
    for mode in (
        SineWaveMode(),
        SingleCarrierMode(single_carrier.BPSK),
        SingleCarrierMode(single_carrier.QPSK),
        SingleCarrierMode(single_carrier.QAM16),
        OfdmMode(single_carrier.QPSK),
        OfdmMode(single_carrier.QAM16),
        TdmaMode(single_carrier.QPSK),
        TdmaMode(single_carrier.QAM16),
        OfdmaMode(single_carrier.QPSK),
        OfdmaMode(single_carrier.QAM16),
    )
}


def get_mode(name: str) -> Mode:
    try:
        return MODES[str(name)]
    except KeyError:
        raise ValueError(f"Unsupported mode '{name}'. Valid modes: {sorted(MODES)}") from None
