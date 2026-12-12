# RRS: is it the paper's defense?

What we implemented of Randomized Row-Swap, checked against the paper, what we
deliberately left out, and which tests show the code does what the paper says.
The defense is from *Randomized Row-Swap: Mitigating Row Hammer by Breaking
Spatial Correlation between Aggressor and Victim Rows* (Saileshwar, Wang,
Qureshi and Nair, ASPLOS 2022). The paper was read from its PDF. `docs/replication.md`
covers how the attack on RRS was measured for the report; this file covers
fidelity.

## Mechanism

| Paper | Code | Evidence |
|---|---|---|
| A Hot-Row Tracker per bank, a Misra-Gries (Graphene) tracker: a hit increments; a miss in a full tracker replaces the entry whose count equals the spillover counter with count spillover + 1, else increments the spillover counter (Sec. 4.2). | `rrs.cpp` `update()`: `m_hot_row_tracker` per flat bank, `m_spillover_counter`. | `check_trace` rebuilds the tracker from the logged activations and compares every logged count and spillover with the model: 0 differences over 2,440 activations (tracked config) and over runs with a 6- and a 16-entry tracker that spill and replace constantly (`test_every_logged_step_follows_the_specified_algorithm`). |
| The tracker counts the row the program addressed, in parallel with the table lookup (Fig. 2). | The activated physical row is translated back through the symmetric table and that row is counted, so a swapped row keeps its count. It counted the physical row. | The replay counts the logical row and finds no difference. |
| A swap starts each time a tracked row's count reaches a multiple of T_S, not only the first time (Sec. 4.2). | `count % rss_threshold == 0`. | The replay requires that every logged swap falls on an activation at a multiple of the threshold in the same bank and the same clock, and that no such activation of the sender's row goes unswapped. |
| The swap partner is a uniformly random row of the same bank that the tracker and the table do not hold (Sec. 4.4). | `get_rand_row`: draws rows 0..rows-1 (it drew 0..rows, so row id 65,536 was possible), rejects tracked rows, table rows and the row itself, and the re-swap's second partner. | The replay checks every new swap's destination is in range, different, and not held (0 violations; `test_a_destination_the_tracker_holds_is_reported`). |
| The Row-Indirection Table holds each swap as a pair (X to Y and Y to X); a request to a row in it goes to its partner; entries are locked until the epoch ends (Sec. 4.3). | `rit.cpp` `rit_insert_entry` (both directions, locked), `apply_indirection`. | The replay rebuilds the table from the plugin's own insert and remove lines: every insert equals a swap issued at that clock, every remove names a pair the table holds, and the table never exceeds its capacity. |
| A full table evicts an unlocked (previous-epoch) tuple and undoes it with a swap (lazy eviction; Sec. 4.3-4.4). | `make_room` (in `rrs_core.h`) + an unswap, then the new swap. | The runs with a small tracker and short epochs make 30 and 49 unswaps; the replay classifies each as a swap of a pair the table holds and removes the pair; counts match the plugin's `rss_num_unswaps` exactly. |
| A row that is already swapped in this epoch is re-swapped: the tuple <X,Y> becomes <X,A> and <Y,B> with two new rows (Sec. 4.4). | The locked branch: two fresh swaps. The table now pairs X with A and Y with B, as the data moved (it paired X with B and Y with A). | 61 and 136 re-swaps in the small runs (`rss_num_reswaps`); the replay requires each table insert to equal a swap issued at that clock. |
| The tracker is reset every epoch (64 ms, tREFW) and the table is unlocked (Sec. 4.1). | `m_clk % m_reset_period_clk == 0` (the clock is a `long`; it was an `int`, which overflows after about 1.3 s, and the table was unlocked once per bank). | `test_the_small_configurations_reach_every_table_path`: 3 to 4 epoch resets in the short-epoch runs, each on a multiple of the epoch length, after which the replayed tracker is empty. |
| A swap moves the two rows through two row-sized buffers, 4 row transfers (Sec. 4.4); during it no request to the channel is served (Sec. 5.4). | `issue_swap`: reads of the source and the destination row, then writes to both, 64 bursts each (a row is 1024 columns / 16 per burst), as priority requests that the controller serves ahead of everything else. | 256 swap bursts per swap in every trace (`test_a_swap_moves_four_rows_of_bursts_and_stalls_the_channel`). |
| Traffic the swap causes is not a user's activations: a swap happens once per T_S activations of a row (Sec. 4.5). | The plugin tags its requests (`source_id = -2`) and leaves them out of the tracker. It counted them: each swap added at least 16 counts to both rows, so a hot row swapped about every T_S - 16 activations and the new partner started warm. | The replay counts only the activations the plugin logs as counted; with swap traffic counted it would disagree with the logged counts, and it does not (0 differences). |

## Parameters

| Parameter | Paper | This repository |
|---|---|---|
| T_S | T_RH / 6 = 800 for T_RH 4.8 K | 50 (T_RH 300) in `rrs.yaml`, far below the paper: the attacker-favorable value the report uses. The `rrs_threshold` sweeps run 40-800 and 170 (T_RH 1,024 / 6, the T_RH every defense is evaluated at). |
| Tracker entries | W / T_S, W = 1.36 M activations per bank per epoch, so 1,700 | 13,654 at T_S 50: the same rule with W = 32 ms / tRC = 683 K, for this device's 32 ms epoch. It was 27,307 (the rule for a 64 ms epoch) until 2026-12-11, and 1,700 before that, which is the right size for T_S 800 only. The plugin warns at start-up when a configuration is smaller than the rule for its epoch. |
| Table entries | 4 x (W / T_S) = 6,800 at T_S 800 | 54,616 at T_S 50 (109,228 for the 64 ms epoch until 2026-12-11; 6,800 before that). |
| Epoch | 64 ms (DDR4 tREFW) | 32 ms (`reset_period_ns`), this DDR5 device's tREFW. It was 64 ms until 2026-12-11; results stored before then used 64 ms, which changes only runs longer than 32 ms. |
| Row size, swap time | 8 KB (DDR4); a row transfer 365 ns (45 ns + 128 lines x 2.5 ns), a swap 1.46 us | 4 KB per sub-channel (DDR5; 64 bursts of 5 ns, the same 320 ns of data per row transfer); a swap measured at about 2.0 us, below |
| Geometry | 16 banks, 128 K rows (DDR4) | 64 banks (32 per rank, 2 ranks), 64 K rows (DDR5 16 Gb x8) |
| Random source | PRINCE-CTR (unpredictable) | `std::mt19937`, fixed seed 1337, so runs are reproducible |

## Swap latency, measured

The paper's swap takes about 1.46 us (four row transfers of 365 ns), or 2.9 us
for a swap and an unswap back to back. Here a swap is 256 bursts through the
ordinary DRAM protocol, so it also pays row opens, read-to-write turnarounds
and the controller's row-policy cap. Measured from the plugin's own log (the
decision to the last burst, `SWAP-END` lines):

| Swaps in the episode | Measured stall | Per swap | Paper |
|---|---|---|---|
| 1 | 2,035 ns | 2,035 ns | 1,460 ns |
| 2 (a swap and an unswap or re-swap) | 4,129 ns | 2,064 ns | 2,920 ns |
| 3 | 6,265 ns | 2,088 ns | |

(122, 179 and 63 episodes over the three traced runs: the tracked and the two small configurations.)

A swap here takes 39% longer than the paper's analysis, and the command trace
says why. Reads stream one burst per 8 clocks (5 ns), so the 128 reads of a
swap take 0.64 us. Consecutive writes to one bank group are spaced 16 clocks
(10 ns) by the DDR5-3200AN timing (`nCCDL_WR`), so the 128 writes take 1.28 us,
which is 1.92 us before the four row opens and the read-to-write turnaround. The
paper's 365 ns per row transfer assumes DDR4 streaming at 2.5 ns a line for reads
and writes alike. The plugin streams as fast as the DRAM model allows: freeing the
swap's requests from the row policy's cap of 16 accesses was tried and changed
nothing. Before the burst count was
corrected, a single swap sent 512 bursts and so stalled about 4.1 us.

This is not the paper's number, and the difference matters to the attack: the
receiver counts latencies above a 3,000 ns floor (`RRS_SWAP_CAP_NS`), so a
single swap is below it and only swaps queued behind one another are above it.
Before the fixes the plugin sent twice as many bursts (it stepped columns by 8
where a burst is 16 columns wide).

## Deviations

| Paper | Here | Consequence |
|---|---|---|
| The table is updated when a swap finishes (Sec. 4.4). | When the swap that triggers it is decided. | Requests that arrive during the swap's microseconds already go to the new rows; no data is modelled, so only which row a probe activates differs. |
| A lookup in the table adds 4 cycles to every access (Sec. 4.7). | None. | A performance cost only; not visible to the attack. |
| Eviction chooses an unlocked tuple (Sec. 4.3). | The first unlocked tuple whose rows the tracker does not hold, in hash order; the plugin stops (an uncaught exception, so gem5 exits non-zero) if none exists. | Never reached by the attack. A configuration whose table is smaller than one epoch's locked pairs stops the run, which is how the first small test configurations failed. The run is then recorded as a failed trial with the log kept (`Simulation.run` raises on a non-zero exit), never averaged in. |
| A re-swap of a tuple from a previous epoch is not described. | The pair is undone, then the hot row (back at its home) is swapped with a new random row. The code first swapped the row the controller had activated, which after the undo held the other row's data: the innocent row moved and the hot row stayed home. | Rare (it needs a second epoch); counted as a swap and an unswap. |
| The tuple <X,Y> becomes <X,A> and <Y,B> in a re-swap (Sec. 4.4). | The plugin swaps X with A and Y with B and installs those tuples. | The swaps move four rows (a 4-cycle), which a table of symmetric pairs describes only approximately; no data is modelled, so only which row a probe opens differs. |
| A table or queue that is too small is a sizing error. | Several paths stop the run: the core throws when no row is left to swap with, the table overflows or no unlocked pair can be evicted, and the plugin throws when its priority queue cannot hold a swap (the address mapper's own table-full and no-unlocked-entry checks still call `exit(1)`). gem5 exits non-zero with the message in its log, so the trial is recorded as failed. | A configuration smaller than the rule above fails loudly. |
| Hardware CAT structures, conflict-free by construction (Sec. 6). | Ideal associative tables (`unordered_map`). | The same behavior; the cost is not modelled. |
| DDR4, 16 banks, 128 K rows. | DDR5, 64 banks, 64 K rows. | W in 64 ms stays about 1.36 M (tRC 46.9 ns), but DDR5 refreshes every 32 ms, so an epoch holds at most 683 K, and the tracker and table are sized for that. |

## A fix in the shared address mapper

`addr_mapper/impl/rit.cpp` is the mapper that PRAC and RFM load too
(`RoBaRaCoCh_with_rit`), so the change to `is_rit_locked` needed checking against
them. The old version read the table with `operator[]`, which inserts a
default entry (destination row 0, unlocked) for a row the table does not hold.
That entry would count against the table's capacity and redirect the row's
later accesses to row 0. It is a real bug, but a latent one:

- The only caller of `is_rit_locked` on this branch is `rrs.cpp`, and the old
  plugin called it only after `check_rit` had found the row, so the entry
  always existed. PRAC and RFM load the mapper but never call it.
  `tests/test_rit.py` compiles the mapper and shows that the old code adds an
  entry for an absent row and the new code does not; it fails on the old code
  (measured: the old mapper reported a table of one entry after one query).
- The new plugin also checks `check_rit` first, so it never asks about an absent
  row either: the fix is hardening against a future caller, not a change in any
  result.
- Measured: the RFM and PRAC proofs of concept run against a Ramulator built
  with the old `rit.cpp` and one built with the new give the same guest log and
  the same simulator statistics (everything but host time and the process id).
  So no other defense's results change.

## What a swap does to a row

The paper counts the activations a swap adds to a row (its "latent" activations)
in the security analysis of its successor, and a swap that streams a row through
the controller reads it and writes it. The plugin logs, per episode, the reads,
writes and activations of every row of a swap, and the replay requires each
swapped row to be read once and written once per swap (64 bursts each) and no
other row to be touched. In the 122 single-swap episodes of the three traced
runs every swapped row was activated **exactly once** (244 of 244 rows): the
read and the write of a row hit the same open row. (A refresh that lands inside
the 2 us swap closes the row and costs a second activation; SRS's larger run
shows that happening to 6% of rows. The test allows one or two and requires
most to be one.) The activation of a swap's
rows by the swap itself is therefore one per row, which is what the paper assumes.

`rss_audit_max_row` is the most activations any physical row received in an epoch,
swap traffic included, counted independently of the tracker: 89 in the tracked
configuration (T_S 50) and 39 and 83 in the two small ones (T_S 8 and 4, with a
tracker of 16 and 6 entries that spills, so rows are swapped less often than the
threshold says).

## A long worst-case hammer: the latent-activation weakness

`attacks/audit` hammers N rows of one bank for 900,000 accesses on two cores
(about 270 ms, four of the 64 ms epochs then used), with the paper-sized tables for T_S 50. **The
audit program is not on this branch**: the PRAC, SRS and DREAM-R fidelity
branches add it (`attacks/audit`, an `audit` entry in `defenses.py`), and the
figures below were measured with it before this branch was reviewed. They were
not re-measured here; once those branches are merged they reproduce with

```python
import dataclasses
from pathlib import Path
from leakyhammer import sim
from leakyhammer.defenses import get_defense

rows = 8  # 1, 2, 8 and 64 in the table
audit = dataclasses.replace(
    get_defense("audit"), config_file="rrs.yaml", poc_options=f"{rows} 900000 1"
)
log = sim.poc(audit, Path("audit_out")).run()
# read rss_num_swaps, rss_audit_max_row and rss_audit_max_victim from the log
```


| Rows hammered | Swaps | Most activations of one physical row | Most on one victim row |
|---|---|---|---|
| 1 | 71,984 | 8,731 | 8,783 |
| 2 | 71,972 | 4,391 | 4,443 |
| 8 | 71,816 | 1,135 | 2,270 |
| 64 | 71,028 | 185 | 370 |

Far above T_S, and it is the swap itself that does it: each re-swap of a hot
pair moves both rows to new places and reads and writes the pair's original
physical rows, so those home rows are activated once per re-swap while the
program's own activations go elsewhere. The count grows with the run's length
and is concentrated when few rows are hammered. This is the latent-activation
weakness the SRS paper describes in RRS; our RRS reproduces it, and the same
audit on our SRS stays near 104 (`docs/fidelity/srs.md`). It is a property of
the design the paper specifies, not a defect to fix here.

The first run of this audit failed with "no row left to swap with": the table
was sized for 109,228 entries in a bank of 65,536 rows, so it never counted as
full and never evicted older pairs, and the bank ran out of partners. A table now
counts as full when it holds the bank's rows minus four
(`test_a_table_larger_than_the_bank_still_evicts_before_rows_run_out`).

## Do the tests notice a broken plugin?

`tools/mutate tests/mutants/rrs_core.yaml` applies 18 deliberate bugs to
`rrs_core.h`: a swap at every activation past the threshold, a tracker that counts
the physical row, a spillover that never grows or replaces the wrong entry, a
partner that may be tracked, in the table, or the same as the other new partner, a
pair that is not locked or only one-directional, an epoch that does not unlock or
clear, an eviction that takes a locked or a tracked pair or makes no room, a
re-swap that moves the wrong row or keeps the old pair, an unswap not marked. The
first version of this check ran the mutants against the simulator-level tests and
five of eleven survived (the tracker's spillover and key and the partner rules were
invisible to them, because a 65,536-row bank almost never draws an excluded row), so
the decisions moved into the core and its own tests, with a 12-row bank where
exclusions matter. All 18 are killed (the 18th, the table capped by the bank's rows, was added in review; an anchor of the eviction mutant had gone stale when the cap was added, so the tool stopped there before the review) (one more change, dropping the
partner-differs-from-the-row test, changes nothing and is not listed).

`tests/mutants/rrs.yaml` builds ten bugs of the plugin's adapter into the simulator
(swap traffic counted, the tracker's key logged wrongly, an epoch that does not clear
or unlock, a table entry not mirrored into the address mapper, a row of twice the
bursts, swap data moved to the wrong rows or bank). The first run left four alive:
the mapper's table and the swap's own traffic were checked by nothing. They are now
checked (`rss_table_mismatches` must be 0, and the replay requires each row of a
swap to be read and written once per swap). All 10 are killed.

## Does the attack still work?

The sweep below ran before the previous-epoch re-swap was corrected (last row
of the deviations table); that path needs a second epoch, which these runs
(16 to 26 ms long, against an epoch of 64 ms then and 32 ms now) never reach,
so its numbers do not change.

The noise sweep (`rrs_threshold`: four data patterns of 100 bytes; "noise" is
the mean over three noise rates) with the plugin as it was and as it is now.
The tracker and table are 1,700 and 6,800 entries before (the size for
T_S 800) and sized by the paper's rule after. Capacity in Kbps:

| T_S | Baseline BER before | after | Baseline cap before | after | Noise BER before | after | Noise cap before | after |
|---|---|---|---|---|---|---|---|---|
| 40 | 0.271 | 0.266 | 6.9 | 8.0 | 0.296 | 0.380 | 5.4 | 2.0 |
| 50 | 0.432 | 0.113 | 0.6 | 23.6 | 0.426 | 0.281 | 0.7 | 6.9 |

At T_S 50 the corrected plugin leaks far more than the report's measurement
(0.43, a nearly closed channel, in `docs/replication.md`). The change comes from
the plugin itself, not from a different attack: the sender and receiver are the
same binaries. The ablation below isolates which fix accounts for it. The plugin
was then rewritten as a tested core
with an adapter, and the tracker's key changed to the program's row; **the sweep
re-run on that final plugin gives the same numbers to the digit** (BER 0.113 and
0.281 at T_S 50, 0.266 and 0.380 at T_S 40), so neither change moved the channel.

### Which fix moves the channel (T_S 50)

One simulator build with each fix behind a switch that puts the old behavior back
(the switches are not in the tree; the library is `build/snap/ablate` of the
working copy that measured this). The same four patterns and noise rates (0, 200,
263, 325 ns), 16 runs each, T_S 50. "Noise" is the mean over the three noisy rates:

| Plugin | Baseline BER | Noise BER |
|---|---|---|
| Corrected plugin (all fixes) | 0.113 | 0.281 |
| minus the corrected swap size (4 x 64 bursts; back to 4 x 128) | **0.431** | **0.433** |
| minus "swap traffic is not counted" (the tracker counts it again) | 0.117 | 0.291 |
| minus the re-swap's pairing (table pairs X with B, Y with A again) | 0.113 | 0.281 |
| minus "the tracker counts the program's row" (it counts the physical row) | 0.113 | 0.281 |
| minus the paper's sizing (tracker 1,700, table 6,800) | 0.113 | 0.281 |
| All five reverted | 0.432 | 0.426 |

Only the burst count matters: putting back the doubled swap (twice as many bursts
per row as a row has) alone returns the BER to the report's 0.43, and with it
reverted the other four fixes together move nothing (0.432 / 0.426 against the
report's 0.43 / 0.43). Counting the swap's own traffic changes the noisy runs a
little and the quiet ones not at all; the other three reproduce the corrected
plugin's results bit for bit, which is expected for this attack, whose sender
hammers one row that the tracker never overflows and that is swapped once per
T_S activations whichever way the pairs are installed. Those fixes are about
fidelity to the paper (and the audit above), not about this channel. I did not
investigate why a swap twice as long closes the channel; the doubled swap stalls
the channel about twice as long (roughly 4 us rather than 2 us, from the 2,035 ns
measured above), which is all the measurement shows. The leave-one-out runs are one
at a time from the corrected plugin; the five-way run is the old plugin's
behavior in the corrected code, and it matches the original measurement.

Four data patterns are few, and the report's four (0x00, 0x55, 0xAA, 0xFF) are
the friendliest. Eight more (0x0F, 0xF0, 0x33, 0xCC, 0x01, 0x80, 0x7E, 0x81, same
sizes, T_S 50) give a baseline BER of 0.253 and a noisy one of 0.326. Over all
twelve patterns the baseline BER is 0.206 (about 12.8 Kbps of a raw 48.2) and the
noisy one 0.311 (about 5.1 Kbps). The 23.6 Kbps above is the four-pattern figure.
The report's RRS rows were measured with the plugin as it was and should be read
with that in mind.

## What is not shown

- **The security guarantee** (the paper's analysis that a row is swapped
  before it reaches T_RH, with the bound on the attacker's success); nothing
  here models bit flips or the destination rows' counts beyond the exclusion.
- **Performance** (the paper's slowdowns, the 68 swaps per epoch of benign
  workloads).
- **The security guarantee beyond the audit above**: the audit counts activations
  of physical rows but does not model victims' disturbance or an attacker that
  adapts to where its rows were swapped.
- **The 400 to 500 ns spike** the report describes for RRS. The model's
  swap stalls are microseconds (above).

## Reproducing

```
uv run pytest tests/test_rrs_core.py tests/test_rrs_trace.py   # 31 tests, seconds
uv run pytest tests/test_rrs.py                       # 3 simulator runs, ~20 s
uv run python tools/mutate tests/mutants/rrs_core.yaml   # 18 mutants of the core
uv run python -m leakyhammer.experiments.noise_sweep.run --config rrs_threshold -j 32
```

The traced runs are the RRS proof of concept with `debug` on: the tracked
configuration, and two with a low threshold, a 6- to 16-entry tracker and a
table and epoch short enough that the table evicts, pairs are undone and
re-swapped, and the tracker spills and resets. The simulator's output and the
guest's share one stream, so a log line is occasionally cut in half; the replay
treats a missing line as a missing line, and the tests compare counts with the
plugin's own stats (`rss_num_swaps`, `rss_num_unswaps`, `rss_num_reswaps`).
