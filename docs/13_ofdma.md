# OFDMA downlink

Implemented in `dsp/ofdma.py` on top of the [coded OFDM](11_ofdm.md) link. Modes
`OFDMA-QPSK` and `OFDMA-16QAM` are in the mode registry. Simulated and tested on
simulated signals only; no over-the-air run yet.

One transmitter serves several users (2 by default) **at the same time, on
different subcarriers**. It is the frequency-domain counterpart of the
[TDMA downlink](12_tdma.md): both give every user an orthogonal share of the
resources (TDMA: 1/N of the time, OFDMA: 1/N of the data subcarriers), so neither
causes interference between users. They are the orthogonal-multiple-access
references for NOMA and rate splitting.

## Frame

Every frame is one OFDM frame shared by all users:

| Part | Content |
| --- | --- |
| Preamble | STF + LTF, the same as plain OFDM, **once for all users** |
| Pilots | The same 4 pilots (±7, ±21) and pseudo-random signs as plain OFDM, shared |
| Data subcarriers | The 48 data subcarriers split into equal shares, one per user |
| Payload of user k | `data_bits` of user k (the same sequence as its TDMA slot), CRC-32, rate-1/2 code and interleaver, mapped only onto its own subcarriers |

There is no header: every frame carries every user, and a receiver knows its
subcarriers from its user number (fixed allocation, known at both ends). With
2 users each user has 24 data subcarriers, so its payload needs twice as many
OFDM symbols as in plain OFDM; the frame lasts as long as the longest share.

| Allocation | Subcarriers of user k | Use |
| --- | --- | --- |
| `blocks` (modes, default) | One contiguous block; with 2 users, user 1 gets -26..-1 and user 2 gets +1..+26 | Like LTE resource blocks; a user can be given the part of the band where its channel is best |
| `interleaved` (simulation) | Every N-th data subcarrier | Spreads every user over the whole band (frequency diversity) |

The number of users must divide the 48 data subcarriers: 1, 2, 3, 4, 6 or 8.
Every user gets the same per-subcarrier power as in plain OFDM, so the total
transmit power is the same as for TDMA and OFDM.

| Setting | Where | Default |
| --- | --- | --- |
| Number of users | `rf.users` (YAML or `/api/start`) | 2 |
| User of a receiving group | `clusters.groups.<G>.user` (local) or `node.user` (Raspberry Pi) | position of the group (A = 1, B = 2) |
| Silence after each frame | `rf.gap_us` | 0 |

## Receiver

1. Find the preamble, correct the carrier offset and estimate the channel on the
   whole band, as in plain OFDM.
2. Track phase and clock offset with the shared pilots.
3. Equalize and demodulate **only the own subcarriers**, then deinterleave,
   decode and check the CRC of the own payload.

`ofdm.demodulate` does the work for both techniques: an OFDMA share is a frame
whose `data_columns` are a subset of the data subcarriers.

## Metrics

The OFDM metrics of the own share (see [Coded OFDM](11_ofdm.md)), plus `user`:

| Field | Meaning |
| --- | --- |
| `user` | User number this radio received as |
| `snr_db` | SNR over the **own data subcarriers** only |
| `csi_db`, `snr_per_subcarrier_db` | Whole band, as in plain OFDM (both users' subcarriers) |
| `throughput_bps` | User payload per frame period, 0 if the CRC fails |

There is no `header_ok`: the dashboard shows "User k · own subcarriers" instead of
TDMA slots.

## Simulation

```bash
python scripts/simulate_ofdma.py              # both users with the same SNR
python scripts/simulate_ofdma.py --gap 6      # user 2 is 6 dB weaker
python scripts/simulate_ofdma.py --allocation interleaved
```

It simulates TDMA and OFDMA with the same payload per user (4096 bits, 1 MS/s,
1 kHz CFO, 30 captures per point) and writes a CSV and a plot to `data/exports`.
Results (simulated, 2 users, 6 dB gap):

| | TDMA sum rate | OFDMA sum rate | OFDMA gain |
| --- | --- | --- | --- |
| QPSK, no errors | 556.5 kb/s | 578.5 kb/s | +4.0 % |
| 16QAM, no errors | 1044.9 kb/s | 1125.3 kb/s | +7.7 % |

- **BLER against SNR is the same for both techniques**: each user sees the same
  SNR per subcarrier and uses the same code.
- **OFDMA carries more data per second** because all users share one preamble and
  there is no header; TDMA repeats preamble and header in every slot. With 16QAM
  the OFDMA sum rate is even above one user served with plain OFDM (1067 kb/s),
  because the preamble is spread over more payload.
- With equal shares, the weaker user sets the minimum-user throughput, as in TDMA.

## Interference and allocation (tests)

`tests/test_ofdma.py` puts noise only on subcarriers +1..+26:

- With `blocks`, only user 2 (the upper block) loses its frames; user 1 still
  decodes. Its SNR also drops (about 30 → 14-21 dB), because the shared pilots
  ±7, ±21 and the channel estimate near the block edge see the interference.
- With `interleaved`, the same interference hurts both users equally.

So blocks let the transmitter keep one user away from a bad part of the band, and
interleaving shares the damage: a choice that matters with frequency-selective
channels or narrowband interference, not with the flat channel at 40 cm.

## Limits

- Equal shares only; no allocation by channel quality yet (the next step for
  rate regions, together with unequal TDMA slots).
- The allocation is fixed and known at both ends; there is no control channel.
- The receiver decodes only its own subcarriers; every payload is fixed and known,
  so BER can be measured.
