from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from pluto_monitor.hardware.receiver import analog_bandwidth


# pyadi-iio expects DAC codes up to 2**14 in magnitude. Every mode is sent with the
# same RMS while it transmits, FULL_SCALE / BACKOFF_DB, so the TX gain sets the same
# average power for all modes. 10 dB covers the peak-to-average ratio of every
# OFDM, TDMA and OFDMA frame of the default settings; a rarer higher peak is
# clipped sample by sample instead of lowering the whole waveform.
FULL_SCALE = 2 ** 14
BACKOFF_DB = 10.0
TARGET_RMS = FULL_SCALE / 10 ** (BACKOFF_DB / 20)


def dac_codes(samples: np.ndarray) -> tuple[np.ndarray, float]:
    """Integer DAC codes at TARGET_RMS and the fraction of samples clipped.

    The RMS is taken over the active samples only, so silent gaps after a frame
    do not raise the power inside the frame.
    """
    iq = np.asarray(samples, dtype=np.complex128)
    magnitude = np.abs(iq)
    active = magnitude > 0
    if not active.any():
        raise ValueError("Cannot transmit a zero-power waveform")
    iq = iq * (TARGET_RMS / np.sqrt(np.mean(magnitude[active] ** 2)))
    magnitude = np.abs(iq)
    over = magnitude > FULL_SCALE
    iq[over] *= FULL_SCALE / magnitude[over]
    codes = (np.rint(iq.real) + 1j * np.rint(iq.imag)).astype(np.complex64)
    return codes, float(over.mean())


@dataclass
class TransmitterConfig:
    radio_id: str
    center_frequency_hz: int
    sample_rate_hz: int
    tx_gain_db: float
    rf_bandwidth_hz: int | None = None  # defaults to the sample rate


class PlutoTransmitter:
    def __init__(self, config: TransmitterConfig) -> None:
        self.config = config
        self._device = None

    def connect(self) -> None:
        import adi

        sdr = adi.Pluto(self.config.radio_id)
        sdr.tx_lo = int(self.config.center_frequency_hz)
        sdr.sample_rate = int(self.config.sample_rate_hz)
        sdr.tx_rf_bandwidth = analog_bandwidth(
            self.config.rf_bandwidth_hz, self.config.sample_rate_hz
        )
        sdr.tx_hardwaregain_chan0 = float(self.config.tx_gain_db)
        sdr.tx_cyclic_buffer = True
        self._device = sdr

    def transmit_repeat(self, samples: np.ndarray) -> None:
        if self._device is None:
            raise RuntimeError(
                f"Transmitter {self.config.radio_id} is not connected"
            )

        iq = np.asarray(samples, dtype=np.complex64)
        if iq.size == 0:
            raise ValueError("Cannot transmit an empty waveform")

        if not np.all(np.isfinite(iq)):
            raise ValueError("TX samples must be finite")
        iq, clipped = dac_codes(iq)
        if clipped:
            print(f"Transmitter {self.config.radio_id}: {100 * clipped:.3f} % of the samples "
                  f"exceed the DAC range by more than the {BACKOFF_DB:g} dB back-off and were clipped")

        self._device.tx_destroy_buffer()
        self._device.tx(iq)

    def stop(self) -> None:
        if self._device is None:
            return

        try:
            self._device.tx_destroy_buffer()
        except Exception as exc:
            print(f"Could not stop transmitter {self.config.radio_id}: {exc}")

    def close(self) -> None:
        self.stop()
        self._device = None
