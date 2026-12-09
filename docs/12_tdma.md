# TDMA downlink

Implemented in `dsp/tdma.py` on top of the [coded OFDM](11_ofdm.md) link. Modes
`TDMA-QPSK` and `TDMA-16QAM` are in the mode registry. Simulated and tested over
the air (first runs, see [Over the air](#over-the-air)).

One transmitter serves several users (2 by default) in turn: the downlink case of
Reifert et al. (SPAWC 2024), where the private messages are sent in orthogonal time
slots. It is the reference for [OFDMA](13_ofdma.md), NOMA and rate splitting.

## Superframe

The transmitter repeats a superframe of one slot per user, users numbered from 1:

| Part | Content |
| --- | --- |
| Slot k | Complete OFDM frame: STF + LTF preamble, header symbol, payload of user k |
| Header | One BPSK OFDM symbol, rate-1/2 code: 8-bit user number, 8-bit check, 2 spare bits |
| Payload | `data_bits` of user k (its own fixed pseudo-random sequence), CRC-32, coded and interleaved as in OFDM |

All slots have the same length, so each user gets 1/N of the time. Every slot has
its own preamble, so a receiver can synchronize on any slot. Pilot signs of the
header symbol are fixed, so it can be read before the receiver knows the slot.

| Setting | Where | Default |
| --- | --- | --- |
| Number of users | `rf.users` (YAML or `/api/start`) | 2 |
| User of a receiving group | `clusters.groups.<G>.user` (local) or `node.user` (Raspberry Pi) | position of the group (A = 1, B = 2) |

Every radio of a group receives as that group's user.

## Receiver

1. Find the strongest preamble that is followed by a complete slot. If the best
   candidate starts too late, the next two candidates are tried.
2. Correct the carrier offset and read the header of that slot.
3. Jump to the own slot from the known slot order, wherever it fits in the capture.
4. Detect the own preamble again in a +/-48-sample window (own timing, offset and
   channel), check that its header carries this user, then decode as OFDM.

The capture holds one superframe plus one slot, so it always contains a complete
slot of every user.

## Metrics

The OFDM metrics of the own slot (see [Coded OFDM](11_ofdm.md)), plus:

| Field | Meaning |
| --- | --- |
| `user` | User number this radio received as |
| `header_ok` | 1 if the own slot was found and identified, 0 if a slot was found but not identified (frame lost), empty if nothing was detected |
| `throughput_bps` | User payload per **superframe** duration, 0 if the CRC fails: the rate the user really gets |

Sum rate and minimum-user throughput are computed from the per-user values: live in
the dashboard's Users panel ([web frontend](07_web_frontend.md)) and in the
simulation script. Session logs are analyzed in the thesis data repository
(`tdma_air.py`).

## Simulation

```bash
python scripts/simulate_tdma.py              # both users with the same SNR
python scripts/simulate_tdma.py --gap 6      # user 2 is 6 dB weaker (farther away)
```

Each user receives the whole superframe through its own AWGN channel (2 kHz CFO,
2 MS/s, 2048 bits per user, 60 captures per point). Results (simulated):

- Every frame passes from 4 dB (QPSK) and 11 dB (16QAM) per-sample SNR, the same
  thresholds as plain OFDM. The header is not the limit: slots are identified down
  to about 0 dB.
- Sum rate with two users: 1045 kb/s (QPSK) and 1896 kb/s (16QAM) at 2 MS/s, about
  2% below one user served with plain OFDM; the difference is the header symbol.
- With a 6 dB gap the weaker user sets the minimum-user throughput; TDMA gives each
  user the same time, whatever its channel.

## Over the air

First runs on 2026-12-03: one transmitter (TX gain -20 dB), two receivers about
1 m apart (gain 60, 2482 MHz, 1 MS/s, 4096 bits per user); the transmitter was
moved from one receiver to the other. Not yet a standardized test.

- CRC success against the reported SNR follows the simulation: 16QAM passes from
  about 10 dB, QPSK from about 4-6 dB; no CRC failure above these thresholds.
  The header fails only close to the noise floor.
- Noise floor with the transmitter off (total IQ power, 65 s): 14.9 and 15.1 dB,
  0 false slot detections in 260 captures. The data-aided noise estimate is within
  0.3 dB of it, and the reported SNR is within about 0.5 dB of the SNR derived
  from power and this floor.
- With the transmitter about 1 m away the signal is only about 2 dB above the
  floor, so the minimum-user throughput is about 0. More TX gain (about +15 dB)
  and a fixed, symmetric geometry are needed for the next tests.
- A few short interference bursts were seen with the transmitter on; none with it
  off.

## Gap and spectrogram

`rf.gap_us` puts silence after each superframe (the slots of one superframe stay
back to back); `scripts/plot_spectrogram.py` marks every slot with its user and CRC
result. See [Coded OFDM](11_ofdm.md#gap-and-spectrogram).

## Limits

- Equal slots only; no weighting by channel quality yet.
- The receiver decodes only its own slot. In a real downlink the other users' data
  would not be known; here every payload is fixed, so BER can be measured.
