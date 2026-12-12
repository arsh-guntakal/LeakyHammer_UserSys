# DREAM-C: is it the paper's defense?

What we implemented of DREAM-C, line by line against the paper, what we left
out, and which tests show the code does what the paper says. The defense is
from *DREAM: Enabling Low-Overhead Rowhammer Mitigation via Directed Refresh
Management* (Taneja and Qureshi, ISCA 2025), Sec. 5 and Sec. 6.3. The paper was
read from its PDF (the full text), not from a summary. `docs/dream-c.md` covers
how the defense is attacked and what the attack measured; this file covers only
fidelity.

A rank of our model is what the paper calls a sub-channel: 32 banks (8 bank
groups of 4) that one DRFMab mitigates together, one row per bank. Our device
(DDR5 16 Gb x8) has 65,536 rows per bank; the paper's has 128 K, so the table
here has half the entries.

## Mechanism

| Paper | Code | Evidence |
|---|---|---|
| One counter is shared by a gang of 32 rows, one per bank of a sub-channel (Sec. 5.1). One DCT per sub-channel. | `DreamTracker` keeps one table per rank; `activate(rank, bank, row)` counts in `index(rank, bank, row)`. | `test_one_counter_is_shared_by_one_row_of_every_bank`: one activation in each of the 32 banks fills one counter to 32 and leaves the other rank's at 0. `test_each_entry_covers_exactly_one_row_of_each_bank`: every bank's row-to-entry map is a permutation. |
| The DCT is an untagged table with as many entries as a bank has rows (Sec. 5.4). | `entries = rows_per_bank / vertical_sharing`. | Config line of every traced run: `dct_entries_per_subch=65536`. |
| Random grouping: the entry is the RowID XOR a random per-bank mask; the masks differ between banks and are drawn at boot (Sec. 5.4). Set-associative grouping uses the RowID. | `index()`: `(row mod entries) xor mask[rank][bank][segment]`, or the row alone. | `test_banks_use_different_masks_and_a_seed_fixes_them`, `test_set_associative_grouping_indexes_by_row`; the replay of every logged activation recomputes the entry from the printed masks and finds no mismatch (`test_every_logged_step_follows_the_specified_algorithm`). |
| A counter below T_TH is incremented; a counter equal to T_TH triggers a mitigation round and the next activation sets it to 1 (Sec. 5.4). | `activate()`: below the threshold increment; otherwise a round, then `counter = 1`. | `test_a_round_starts_at_the_threshold_and_restarts_the_counter_at_one`: with T_TH 5 the rounds fall on activations 6, 11, 16. In the replay no activation is logged above the threshold and every round follows an activation seen at the threshold. |
| A round issues 32 ACT and Pre+S commands, then one DRFMab (Sec. 5.4). | The plugin queues `vertical_sharing` DRFMab commands for the rank (`priority_send`, whose result is now checked). The 32 ACT and Pre+S are not issued; their time is added to the DRFMab (next row). | Stat `dream_num_drfm` equals `vertical_sharing` times `dream_num_mitigation` in every traced run (`test_the_log_agrees_with_the_plugins_own_counters`). |
| A DRFMab blocks the sub-channel for 280 ns; a full round blocks it for 411 ns including the ACT and Pre+S (Sec. 5.5). | `nDRFMab` = 2 x BRC x 70 ns = 280 ns, plus `DRFM_sample_ns: 131` (the 32 ACT at tRRD, 411 ns - 280 ns). | `test_the_model_uses_the_papers_drfm_and_reset_times`: the DRFMab time in the log is 410.6 ns. |
| Every entry is reset once per refresh window, tREFW = 32 ms, a few entries per REF so the DRFM load is even (Sec. 5.4). | `advance()`: one entry per rank every `reset_period / entries` clocks, in order; `reset_period_ns: 32000000` (it was 64 ms). | `test_entries_reset_in_order_one_per_rank_each_interval`, `test_a_reset_restarts_a_counter_from_zero`; the replay checks every logged reset is on a 781-clock cadence (488 ns) and in order, and the config line gives 32.0 ms per full table. |
| Vertical sharing: the gang is 32k rows, the table shrinks by k, a round issues k back-to-back DRFMab, and the masks of a bank must differ from one another (Sec. 5.5). | `entries = rows / k`; a bank's rows are split into k segments, each with its own mask, pairwise different within the bank. | `test_vertical_sharing_puts_k_rows_of_each_bank_in_an_entry`; the traced run with k = 2 issues 2 DRFMab in every round and replays without a violation. |
| A row is mitigated at most once per 2 tREFI; DREAM-C keeps an 18-entry queue of recently mitigated group IDs per sub-channel and skips a round for a group in it (Sec. 6.3). | `rmaq_hit_or_insert`: a FIFO of 18 (group, clock) entries per rank; entries older than 2 tREFI are dropped. A skipped round still restarts the counter. | `test_a_group_is_not_mitigated_twice_within_the_rate_limit`, `test_the_rate_limit_queue_forgets_its_oldest_group_when_full`; in the replay a hit follows a hit of the same entry only after 2 tREFI, and a skip only when a hit is that recent. A run at T_TH 6 reaches the limit (184 skips); the tracked T_TH 40 never does. |

## Parameters

| Parameter | Paper | This repository |
|---|---|---|
| T_TH | T_RH / 2, for T_RH 125 to 1000 (Table 6: 62, 125, 250, 500) | 40 by default (T_RH 80, below the paper's range; the attacker-favorable value the report uses); the plugin has no default of its own, `threshold` is required. The `dream_threshold` sweep covers 40, 62, 125, 250, 500. `DRFM_sample_ns` is 0 outside `dream.yaml`, so another config gets 280 ns rounds |
| Vertical sharing k | 1, 2, 4, 8 for T_RH 125, 250, 500, 1000 | 1 in every sweep; pair T_TH 125, 250, 500 with k 2, 4, 8 to follow the paper's table |
| Reset window | tREFW = 32 ms | 32 ms |
| Rate-limit queue | 18 entries per sub-channel | 18 |
| DRFMab / round | 280 ns / 411 ns | 280 ns + 131 ns |
| Rows per bank, DRAM speed | 128 K, DDR5-6000 | 64 K, DDR5-3200 (the model's DRAM; timings are the speed bin's) |

## Deviations

| Paper | Here | Consequence |
|---|---|---|
| The triggering ACT waits for the round and is issued after it. | The plugin sees the ACT as it issues; the DRFMab is queued right behind it and blocks everything that follows. | The count and the number of rounds are the paper's; the one activation that precedes the round is not delayed. |
| 32 ACT and Pre+S commands populate the DARs. | Not issued; their 131 ns is added to the DRFMab. | The stall is 411 ns as in the paper; the row-buffer state of the 32 banks is not disturbed, and those commands are not counted by the tracker. |
| The DRFM refreshes the victim rows of the DAR rows. | Only the stall. There is no per-row state or victim refresh. | The attacker sees the stall, not the rows refreshed. The security guarantee is not tested. |
| The masks are secret, drawn at boot; the attacker does not know them (Sec. 2.1). | Fixed by `seed` (default 42), which the guest programs replicate. | See "Does the channel need the masks?" below. |
| What a skipped round does to the counter is not stated. | It restarts at 1, as after a mitigation (the paper's tolerated-TRH argument for the rate limit treats the skipped group as mitigated). | If the counter were left at T_TH the group would hit again on every following activation. |
| The reset is tied to REF commands. | Tied to the controller clock (one DRAM clock per tick, checked: the last logged clock matches the run's end time). | Equivalent in the long run. |
| 128 K rows and DDR5-6000. | 64 K rows, DDR5-3200. | The table has half the entries; a gang still has 32 rows at k = 1. |

## Does the channel need the masks?

The paper's threat model keeps the masks secret. The guest attack programs
recompute them from the seed. Running the same attack with the plugin seeded
differently (`configs/dream_mask_secrecy.yaml`: BER of the sender's pattern 0x55
and 0xAA, no noise):

| T_TH | Plugin seed (guest assumes 42) | BER |
|---|---|---|
| 40 | 42 (masks known) | 0.305 |
| 40 | 7 | 0.313 |
| 40 | 1234 | 0.346 |
| 250 | 42 (masks known) | 0.390 |
| 250 | 7 | 0.464 |
| 250 | 1234 | 0.453 |

At T_TH 40 a row hammered to the threshold triggers a mitigation by itself, so
the channel does not depend on knowing the masks; the masks only let two rows
share a counter and fill it faster. At T_TH 250 the shared counter matters.

## At the paper's configurations

The paper pairs each threshold with a vertical-sharing factor: T_TH 62, 125, 250
and 500 with sharing 1, 2, 4 and 8 (gangs of 32 to 256 rows). The guest attack's
gang arithmetic assumes the plugin's table size, so there is a build of it for each
sharing factor (`dream`, `dream_k2`, `dream_k4`, `dream_k8`; the table is a build
constant), and the receiver's latency band is wider for sharing 4 and 8, whose rounds
stall the rank for about 1.6 and 3.3 us. (The first measurement at sharing 4 and 8
used a table size of 65,536 and a 1.3 us band; its BER of 0.55 to 0.6 said nothing
about the defense and is discarded.) Four report patterns, then eight more
(0x0F, 0xF0, 0x33, 0xCC, 0x01, 0x80, 0x7E, 0x81) at the first three:

| T_TH / sharing | Baseline BER (4 / all 12 patterns) | Noise BER (4 / all 12) | Same, masks unknown (seed 7, 4 patterns) |
|---|---|---|---|
| 62 / 1 | 0.216 / 0.253 | 0.290 / 0.316 | 0.256 / 0.315 |
| 125 / 2 | 0.305 / 0.300 | 0.352 / 0.366 | 0.336 / 0.383 |
| 250 / 4 | 0.429 | 0.441 | 0.462 / 0.434 |
| 500 / 8 | 0.490 | 0.443 | 0.495 / 0.392 |

The channel is open at sharing 1 and 2 (capacity about 6 to 12 Kbps without noise,
2 to 6 with it) and does not depend on the masks. At sharing 4 and 8 the default
attack decodes close to chance, and **that is the attack's window, not the
defense**: a round of four or eight DRFMab stalls the rank for 1.6 or 3.3 us, the
gang counter needs 250 or 500 activations to fill (about 11 or 22 us of the sender
hammering), and a 20 us window holds a round or two among five refresh spikes. With
a window of 100 us (`dream_k4_w100`, `dream_k8_w100`; `dream_long_window` config,
four patterns, baseline and three noise rates):

| T_TH / sharing | Window | Baseline BER | Noise BER | Decoded density of 1s for sent 0x00, 0x55, 0xAA, 0xFF |
|---|---|---|---|---|
| 250 / 4 | 20 us | 0.429 | 0.441 | 0.12, 0.19, 0.19, 0.28 |
| 250 / 4 | 100 us | 0.253 (8.8 Kbps) | 0.269 (7.7 Kbps) | 0.37, 0.63, 0.64, 0.88 |
| 500 / 8 | 20 us | 0.490 | 0.443 | 0.65, 0.65, 0.65, 0.66 |
| 500 / 8 | 100 us | 0.464 | 0.451 | 0.22, 0.27, 0.26, 0.30 |
| 512 / 8 (T_RH 1024) | 20 us | 0.497 (`noise_sweep --config dream_1024`) | not run | 0.65, 0.66, 0.66, 0.67 |

At sharing 4 the channel is open once the window fits the defense: the decoded 1s
follow the sender's. At sharing 8 even 100 us gives only a weak signal (the 1s
density rises from 0.22 to 0.30), and I did not find the window or calibration that
opens it, so a closed channel at sharing 8 is **not established**: the receiver's
calibration (a spike count against the midpoint of a training preamble's medians)
was built for one 411 ns stall. T_RH 1024 (the appendix's threshold, T_TH = 512
paired with the paper's own sharing 8) reproduces the same inconclusive result as
500 / 8, for the same reason, and more starkly: the training preamble's active
median (4.0 spikes/window) is *below* its quiet median (5.0), so the calibrated
threshold is backwards, and the decoded density of 1s is nearly identical (0.65 to
0.67) whichever byte is sent. This is not a new finding and the 100 us window was
not re-measured at 512. **DREAM-C's covert channel is solidly demonstrated at
lower thresholds** (T_TH up to 250, sharing up to 4; see the table above and "What
we measured" below), not at the appendix's T_RH 1024 specifically.

The rate limit does not change any of this: runs at T_TH 40 and 62 with an 18-entry
queue and with none give identical results to the digit, because the attack's
rounds for one group are further apart than two tREFI.

## Does the defense hold? A worst-case hammer, audited

The paper's guarantee is that no row receives T_RH activations unmitigated, with
T_TH = T_RH / 2 so that a table reset in the middle of a count is safe. The model
has no bit flips, but the plugin keeps an independent count of the activations each
row received since a DRFMab last mitigated it (`rh_audit.h`; a round names the gang it
mitigates, and the auditor resets exactly those rows when the DRFMab issues). A
program that hammers N rows of one bank round-robin as fast as it can
(`attacks/audit`, 60,000 accesses, 120,000 activations with the second core) gives:

| Configuration | T_RH (2 x T_TH) | Rows hammered | Most activations of one row, unmitigated |
|---|---|---|---|
| T_TH 40, sharing 1 | 80 | 1 | 80 |
| | | 2 to 1,024 | 41 |
| T_TH 62, sharing 1 | 124 | 1 to 512 | 63 |
| T_TH 250, sharing 4 | 500 | 1 | 300 |
| | | 2, 8, 64 | 424, 297, 431 |
| | | 512 | 118 (no row reaches the threshold) |

Every count is below T_RH. A row gets T_TH + 1 activations (the activation that
triggers a round has already issued when the DRFMab queues). The 80 for a single
hammered row is the rate limit at work: the group is hit again within two tREFI, so
every second round is skipped, and the row reaches 2 T_TH, the paper's own
statement that the limit raises the tolerated threshold (by at most 75). With sharing
4 the four DRFMabs of a round stall the rank for 1.6 us and activations that arrive meanwhile add to the
count, up to 431. This hammer is not the paper's adversary: it does not time its
activations to the moment a table entry resets, so the doubling a reset allows (the
reason for T_RH / 2) is exercised only as far as a run happens to hit it.

**Long runs, across refresh windows.** The same hammer for 900,000 accesses
(112 to 122 ms of simulated time, three and a half tREFW, so every table entry is
reset several times) gives:

| Configuration | T_RH (2 x T_TH) | Rows hammered | Most activations of one row, unmitigated |
|---|---|---|---|
| T_TH 40, sharing 1 | 80 | 8, 64 | 80 |
| | | 1 | 106 |
| T_TH 40, entries reset every 1 ms | 80 | 1, 8 | 120, 80 |
| T_TH 62, sharing 1 | 124 | 2, 32 | 124, 118 |
| T_TH 250, sharing 4 | 500 | 2, 32 | 500, 480 |

With many rows the worst row reaches **exactly T_RH**, and never more: the
case the paper's T_RH / 2 rule is for, where a reset lands in the middle of a count
and the row gets T_TH before it and T_TH after it. Over a short run (60,000
accesses) the same hammer stopped at T_TH + 1. A single hammered row goes past
T_RH (106 against 80, and 120 against 80 with entries resetting every
millisecond), because the rate limit skips every second round for a group that is
hit again within two tREFI (22,497 skipped rounds in the run); the paper says the
limit raises the tolerated threshold by at most 75, and 106 - 80 and 120 - 80 are
26 and 40. The rule "no row reaches more than T_RH" therefore holds with the limit
off and holds up to the paper's own allowance with it on.

## Measured effect of the fixes

The noise sweep (`dream_threshold`: four data patterns of 100 bytes; "noise" is
the mean over three noise rates) before and after the fixes. "Report" is the
table in `docs/dream-c.md` at the start of this work (the corrected attack on the
earlier plugin, not the original report's attack); "rules" has the counter
rule, 32 ms reset and rate limit; "final" adds the 411 ns round. Capacity in
Kbps, from a raw rate of 47.81:

| T_TH | Baseline: attack fix only | rules | final | Noise: attack fix only | rules | final |
|---|---|---|---|---|---|---|
| 40 | 9.19 | 10.75 | 7.28 | 8.56 | 9.57 | 5.94 |
| 62 | 12.88 | 13.96 | 11.83 | 6.77 | 9.36 | 6.28 |
| 125 | 6.69 | 8.24 | 7.33 | 3.42 | 3.94 | 3.68 |
| 250 | 1.79 | 2.22 | 2.22 | 1.51 | 1.74 | 1.62 |
| 500 | 0.10 | 0.12 | 0.12 | 1.40 | 1.37 | 0.42 |

The channel survives the fixes and keeps its shape (capacity falls as T_TH
rises), at a lower level at the lowest thresholds with the longer round. The
rate limit never triggers at these thresholds in the proof of concept, and the
counter rule moves a mitigation by one activation, so the "rules" column
differs from the report mostly through the 32 ms reset and run-to-run
placement of the receiver's probes; the simulation is deterministic, so these
are exact for this build, but the cells average 4 (baseline) or 12 (noise)
runs and small differences are not significant. The proof of concept decodes
`UTECE` as `?TE??` with 9 of 40 bits wrong, against `TTE??` with 7 before; it
did not decode cleanly before either.

## What is not shown

- **The security guarantee**: that no row reaches T_RH activations unmitigated.
  The model has no victim refresh.
- **Performance**: the paper's slowdowns (Fig. on grouping and sensitivity) are
  for SPEC and GAP workloads on a different DRAM; not reproduced.
- **The 32 ACT and Pre+S commands themselves.**
- **Mutation testing of the simulator-level tests.** The replay checks are
  exercised on synthetic good and bad logs (`tests/test_dream_trace.py`); a
  deliberately broken plugin was not built to show the simulator-level tests
  fail. The tracker's own tests were mutation-tested (below).

## Do the tests notice a broken tracker?

`tools/mutate tests/mutants/dream_tracker.yaml` applies 13 deliberate bugs to
`dream_tracker.h` one at a time (a round one activation late, the counter restarting
at 0, a rate limit that never hits, never ages or never evicts, no random mask,
a reset one interval late or skipping entries or not clearing, a gang row that
ignores the mask, repeated masks in a bank, a skip reported as a mitigation, a
segment ignored) and requires `tests/test_dream_tracker.py` to fail on each. The
first run killed 12; the survivor was the distinct-masks rule, which no test
could see because a random draw rarely repeats in a table of 65,536 entries. The
test now uses a table of 8 entries, where repeats are certain, and all 13 are killed.

## Reproducing

```
uv run pytest tests/test_dream_tracker.py tests/test_dream_trace.py   # 23 tests, seconds
uv run pytest tests/test_dream.py                                     # 3 simulator runs, ~1 min
uv run python -m leakyhammer.experiments.noise_sweep.run --config dream_mask_secrecy -j 12
```

The traced runs are the DREAM-C proof of concept with the plugin's `debug` on:
the tracked configuration, T_TH 6 (to reach the rate limit) and vertical sharing
2. The simulator's output and the guest's share one stream, so a log line is
occasionally cut in half; the replay treats a missing line as a missing line,
and the tests compare counts with the plugin's own stats
(`dream_num_acts`, `dream_num_mitigation`, `dream_num_drfm`, `dream_num_skips`),
which cannot be corrupted.
