"""OFDMA downlink: one transmitter serves several users at once, on different subcarriers.

Every frame is one coded OFDM frame (same preamble, pilots and symbol timing as
plain OFDM) whose 48 data subcarriers are split between the users. Each user
has its own payload, CRC, convolutional code and interleaver, mapped only onto
its own subcarriers. All users share the preamble and the pilots, so a receiver
estimates the channel on the whole band and then decodes only its subcarriers.

No header is needed: every frame carries every user, and a receiver knows its
subcarriers from its user number (fixed allocation, known at both ends).

Allocations:
  blocks       contiguous groups of subcarriers (user 1 the lowest frequencies)
  interleaved  subcarrier c goes to user (c mod users) + 1

A user's throughput is its payload over the whole frame period.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from typing import Any

import numpy as np

from pluto_monitor.dsp import fec, ofdm
from pluto_monitor.dsp.single_carrier import Modulation, payload_bits

MAX_USERS = 8
ALLOCATIONS = ("blocks", "interleaved")


def allocate(users: int, allocation: str = "blocks") -> tuple[np.ndarray, ...]:
    """Data subcarriers of every user, as indices into ofdm.DATA (equal shares)."""
    if allocation not in ALLOCATIONS:
        raise ValueError(f"allocation must be one of {ALLOCATIONS}")
    if not 1 <= users <= MAX_USERS or ofdm.DATA.size % users:
        valid = [n for n in range(1, MAX_USERS + 1) if ofdm.DATA.size % n == 0]
        raise ValueError(f"users must divide the {ofdm.DATA.size} data subcarriers: one of {valid}")
    columns = np.arange(ofdm.DATA.size)
    if allocation == "blocks":
        return tuple(np.split(columns, users))
    return tuple(columns[user::users] for user in range(users))


@dataclass(frozen=True, eq=False)
class OfdmaUser:
    """One user's share of an OFDMA frame, seen as a frame of its own by ofdm.demodulate."""

    parent: "OfdmaFrame"
    user: int

    @property
    def modulation(self) -> Modulation:
        return self.parent.modulation

    @property
    def data_bits(self) -> int:
        return self.parent.data_bits

    @property
    def data_columns(self) -> np.ndarray:
        return self.parent.columns[self.user - 1]

    @cached_property
    def message(self) -> np.ndarray:
        # Same payload as the user's TDMA slot, so both techniques carry identical data.
        return ofdm.OfdmFrame(self.modulation, self.data_bits, user=self.user).message

    @property
    def bits_per_symbol(self) -> int:
        return self.data_columns.size * self.modulation.bits_per_symbol

    @property
    def needed_symbols(self) -> int:
        return -(-fec.coded_length(self.message.size) // self.bits_per_symbol)

    header_symbols = 0

    @property
    def data_symbols(self) -> int:
        return self.parent.data_symbols

    @property
    def symbols(self) -> int:
        return self.parent.symbols

    @property
    def samples(self) -> int:
        return self.parent.samples

    @property
    def pilots(self) -> np.ndarray:
        return self.parent.pilots

    @property
    def grid(self) -> np.ndarray:
        return self.parent.grid

    @cached_property
    def coded(self) -> np.ndarray:
        """Coded bits padded with known bits to fill the user's subcarriers in every symbol."""
        bits = fec.encode(self.message)
        return np.concatenate([bits, payload_bits(self.data_symbols * self.bits_per_symbol - bits.size)])

    @cached_property
    def permutation(self) -> np.ndarray:
        return fec.interleaver(self.coded.size)

    @cached_property
    def transmitted_bits(self) -> np.ndarray:
        return self.coded[self.permutation]

    @cached_property
    def data(self) -> np.ndarray:
        symbols = self.modulation.modulate(self.transmitted_bits)
        return symbols.reshape(self.data_symbols, self.data_columns.size)


@dataclass(frozen=True, eq=False)
class OfdmaFrame:
    """One OFDM frame shared by `users` users (numbered from 1); gap_samples of silence follow it."""

    modulation: Modulation
    data_bits: int
    users: int = 2
    allocation: str = "blocks"
    gap_samples: int = 0

    def __post_init__(self) -> None:
        allocate(self.users, self.allocation)  # validates both
        if self.gap_samples < 0:
            raise ValueError("gap_samples must not be negative")

    @cached_property
    def columns(self) -> tuple[np.ndarray, ...]:
        return allocate(self.users, self.allocation)

    @cached_property
    def shares(self) -> tuple[OfdmaUser, ...]:
        return tuple(OfdmaUser(self, user) for user in range(1, self.users + 1))

    def share(self, user: int) -> OfdmaUser:
        if not 1 <= user <= self.users:
            raise ValueError(f"user must be between 1 and {self.users}")
        return self.shares[user - 1]

    @cached_property
    def data_symbols(self) -> int:
        return max(share.needed_symbols for share in self.shares)

    @property
    def symbols(self) -> int:
        return self.data_symbols

    @property
    def samples(self) -> int:
        return ofdm.PREAMBLE_LEN + self.symbols * ofdm.SYMBOL

    @property
    def period(self) -> int:
        return self.samples + self.gap_samples

    @property
    def capture_samples(self) -> int:
        """Two periods always hold one complete frame, wherever the capture starts."""
        return 2 * self.period + 16

    @cached_property
    def pilots(self) -> np.ndarray:
        # Same pseudo-random pilot signs as plain OFDM.
        return ofdm.pilot_values(self.symbols)

    @cached_property
    def grid(self) -> np.ndarray:
        values = np.empty((self.symbols, ofdm.USED.size), dtype=np.complex128)
        for share in self.shares:
            values[:, ofdm._DATA_IN_USED[share.data_columns]] = share.data
        values[:, ofdm._PILOT_IN_USED] = self.pilots
        return values

    def waveform(self) -> np.ndarray:
        body = ofdm._to_time(self.grid, ofdm.USED)
        with_prefix = np.concatenate([body[:, -ofdm.N_CP:], body], axis=1)
        gap = np.zeros(self.gap_samples, dtype=np.complex64)
        return np.concatenate([ofdm.PREAMBLE, with_prefix.ravel(), gap]).astype(np.complex64)


def analyze(frame: OfdmaFrame, iq: np.ndarray, sample_rate_hz: float, user: int) -> dict[str, Any]:
    """Receive the subcarriers of `user`: the OFDM metrics of its share plus `user`.

    snr_db covers only the user's data subcarriers; csi_db and
    snr_per_subcarrier_db cover the whole band, as in plain OFDM.
    """
    share = frame.share(user)
    total, centered = ofdm.prepare(iq)
    found = None if centered is None else ofdm.detect(centered, centered.size - frame.samples)
    if found is None:
        result = ofdm.empty_result(total)
    else:
        start, cfo = found
        result = ofdm.demodulate(
            share, ofdm.derotate(centered, cfo), start, cfo, total, sample_rate_hz,
            period_samples=frame.period,
        )
    result["user"] = float(user)
    return result
