# Coded OFDM

Implemented in `dsp/ofdm.py` (frame and receiver), `dsp/fec.py` (code and CRC) and
`dsp/channel.py` (simulated channel). Modes `OFDM-QPSK` and `OFDM-16QAM` are in the
mode registry. Simulated, plus one initial over-the-air run (1 TX, 1 RX on one PC,
2026-11-24, 1 MS/s, 4096 bits, moving receiver, distance not recorded): the CRC
passed from about 4 dB SNR (QPSK) and 8-10 dB (16QAM). Static runs at a fixed
distance and the recommended 2 MS/s are still pending.

## Parameters and reasons

| Parameter | Value | Reason |
| --- | --- | --- |
| Sample rate | 2 MS/s recommended | 31.25 kHz spacing: 1% residual offset gives about -35 dB ICI |
| FFT / prefix | 64 / 16 samples | 8 us prefix at 2 MS/s, far above indoor delay spread |
| Subcarriers | 48 data, 4 pilots, null DC | 802.11 layout; the null avoids the receiver's DC offset |
| Preamble | STF 160 + LTF 160 samples | STF corrects up to +/-62.5 kHz at 2 MS/s; LTF gives timing and CSI |
| Code | Convolutional K=7, rate 1/2 (133/171), CRC-32 | Standard and simple; the CRC gives BLER and throughput |
| Payload | Fixed pseudo-random, interleaved over the frame | Known on both ends, so BER is measurable |

The layout matches the prototypes in the reference papers (48 data subcarriers),
with a 2 MHz instead of a 20 MHz bandwidth. `sps` does not apply.

## Receiver

STF autocorrelation (coarse timing and offset; if the strongest preamble starts too
late for a complete frame, the next two candidates are tried), LTF correlation (exact timing and
fine offset), LMMSE channel estimate, pilot tracking of phase and sample clock,
soft demapping, Viterbi and CRC. The known payload is used only to count errors and
to report SNR, never to decode.

## Metrics

| Field | Meaning |
| --- | --- |
| `ber`, `ber_coded` | Bit error rate before and after FEC |
| `frame_ok` | 1 if the CRC matches; its mean is 1 - BLER |
| `throughput_bps` | Payload rate of the frame including preamble, 0 if the CRC fails |
| `snr_db`, `snr_per_subcarrier_db` | Symbol SNR, total and per used subcarrier |
| `csi_db`, `csi_phase` | Channel on subcarriers -26..-1, 1..26 |
| `cfo_hz` | Carrier offset |

They are in the API and session logs; the dashboard table shows SNR and raw BER.
Undetected frames have no values: count them as lost when computing BLER.

## Simulation

```bash
python scripts/simulate_ofdm.py               # AWGN
python scripts/simulate_ofdm.py --multipath   # three paths
```

It writes a CSV and a plot to `data/exports/`. With 2048 bits and 60 frames per
point, all frames pass from 4 dB (QPSK) and 10 dB (16QAM) per-sample SNR in AWGN.
In AWGN the receiver is about 0.9 dB from theory. Sixty frames cannot resolve BLER
below about 5%.

## Gap and spectrogram

`rf.gap_us` (default 0, up to 100000) adds that much silence after every frame
(TDMA: after every superframe), so packets are separated in time. Captures grow to
hold two periods, and throughput counts the gap. It also exists in the dashboard
for OFDM and TDMA modes.

`scripts/plot_spectrogram.py` draws the spectrogram of recorded captures
(`runtime.save_iq: true`): time against subcarrier, one row per receiving radio.
It decodes every complete packet in the capture on its own and marks it with its
CRC result (and, in TDMA, the user read from its header). Settings that show
several packets at 1 MS/s: `gap_us: 1000`, `samples_per_frame: 20000`.

```bash
python scripts/plot_spectrogram.py                  # newest folder in data/raw
python scripts/plot_spectrogram.py data/raw/iq_<time> --capture 40
```

## Limits

OFDM peaks (9-10 dB PAPR) make the transmitter reduce its average drive by about
3-4 dB compared with the other modes. Decoding time grows with `data_bits`
(limit 16384, multiple of 8) and has not been measured on a Raspberry Pi.
