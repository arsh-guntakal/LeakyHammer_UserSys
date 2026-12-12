# SRS: is it the paper's defense?

SRS existed here only as a renamed copy of RRS (the `row-swap` branch's
`srs.cpp` differed from `rrs.cpp` by 8 lines and still undid a swap before
swapping again, the behavior SRS removes). This branch implements it from the
paper and checks it. The defense is from *Scalable and Secure Row-Swap:
Efficient and Safe Row Hammer Mitigation in Memory Systems* (Woo, Saileshwar
and Nair, HPCA 2023). **The paper was read from arXiv 2212.12613v1 (December
2022), not the IEEE camera-ready**, because the IEEE copy was not available;
numbers may differ slightly in the published version.

## Mechanism

| Paper | Code | Evidence |
|---|---|---|
| RRS swaps a row with a random one of its bank each time its count reaches a multiple of T_S, using a Misra-Gries tracker per bank, reset every epoch (Sec. 2, 5). SRS keeps this. | `SrsCore::activate`: the tracker of RRS, a swap at each multiple of the threshold. | The replay rebuilds the tracker and compares every logged count and spillover: 0 differences over 3,370 activations (tracked config) and runs with a 6- and a 16-entry tracker (`test_every_logged_step_follows_the_specified_algorithm`); `test_a_swap_starts_at_every_multiple_of_the_threshold`. |
| **Swap-only**: a row hit again is swapped with a new random row and the earlier swap is not undone; "RIT tuples have no fixed pairs", so the aggressor's original row is activated once, not once per round (Sec. 5). | `activate` makes one swap per trigger and never an unswap. | `test_a_row_hit_again_is_swapped_again_without_undoing_the_first`: one swap per trigger, none a place-back. In every simulator run most swaps move a row an earlier swap of the epoch had already moved (47 of 49 in the tracked run), with no undo (`test_a_row_hit_again_is_swapped_again_and_never_unswapped`). |
| The table has a real half (a row to where it is) and a mirrored half (a place to the row there); a second swap of A, now at B, with C gives A at C, C at B, B at A (Fig. 9). | `SrsCore` keeps `real` and `mirror`; a swap trades the contents of two physical rows. | `test_the_papers_example_of_a_second_swap_makes_a_three_row_chain` checks exactly the paper's example; `test_the_table_stays_a_permutation_through_many_swaps` checks logical-to-physical and back is the identity for every row after hundreds of swaps. The replay checks that every table change the plugin makes equals the permutation the logged data movement produces. |
| A lock bit is set on the entries a swap touches and cleared when the epoch ends; only previous-epoch (unlocked) entries are evicted (Sec. 5). | `Entry::lock`, `new_epoch()`. | `test_entries_a_swap_touches_are_locked_until_the_epoch_ends`; the replay flags a place-back of a row moved in the current epoch (`test_a_place_back_of_a_row_moved_this_epoch_is_reported`) and finds none. |
| Eviction is lazy: periodically, one previous-epoch entry is put back, at a rate of the epoch divided by the number of entries the previous epoch left (Sec. 6). | `lazy()`, called every `epoch / num_hrt_entries` (or `lazy_period_ns`), a fixed period (see Deviations); one unlocked entry per bank moves toward home. An eager place-back is the fallback when a swap finds no room; it can move the wrong row (see Deviations). | `test_the_lazy_place_back_moves_one_previous_epoch_entry_per_bank_per_call`, `test_lazy_place_back_eventually_restores_every_row`, `test_a_swap_with_no_room_first_places_back_an_unlocked_entry`; in the short-epoch runs 95 and 180 place-backs happen, each on the lazy period and each of an unlocked row. |
| The tracker counts the row the program addressed, so a row keeps its count when it moves (the tracker and the table see the original address in parallel). | `activate()` translates the activated physical row back to its logical row and counts that; the swap acts on the physical row. | The replay counts the logical row from the permutation it rebuilds and finds no difference; the debug log carries both rows. |
| The partner is a random row of the bank (the SRS paper says no more; RRS excludes rows the tracker or table holds, and this follows RRS). | `random_row`: in range, not the row, not tracked, not displaced. | `test_the_partner_is_never_the_row_itself_tracked_or_displaced`; the replay checks every logged partner. |
| The tracker is reset every epoch (64 ms). | `m_clk % reset_period_clk`; the clock is a `long`. | 3 to 4 resets in the short-epoch runs, each on a multiple of the epoch. |
| The table is the same size as RRS's, split in two equal halves (Sec. 5, Table IV). | `rit_entries` is real plus mirrored; the real half holds `rit_entries / 2` displaced rows. | `test_the_table_never_exceeds_its_capacity`; the replay checks the real half. |
| A swap moves two rows through two row-sized buffers (4 row transfers). | `issue_swap`: reads of both rows, then writes to both, 64 bursts each, as priority requests that are not counted by the tracker. | 256 bursts per swap in every trace; measured stall below. |

## Parameters

| Parameter | Paper | This repository |
|---|---|---|
| T_S | T_RH / 6 = 800 at T_RH 4,800 (Scale-SRS: T_RH / 3) | 50 in `srs.yaml`; 40 and 50 in the `srs_threshold` sweep, and 40-800 and 170 (T_RH 1,024 / 6) in the `srs_low_threshold` sweeps (the values RRS runs at) |
| Tracker entries | ACTmax / T_S = 1.36 M / 800 = 1,700 | 13,654 at T_S 50: the same rule with ACTmax = 32 ms / tRC = 683 K, for this device's 32 ms epoch (27,307, the rule for 64 ms, until 2026-12-11); the plugin warns when a config is smaller than the rule for its epoch |
| Table entries | the size of RRS's: four per tracker entry | 54,616 at T_S 50 (109,228 until 2026-12-11) |
| Epoch | 64 ms (the tracker's counters use two 32 ms halves) | 32 ms, this DDR5 device's tREFW. It was 64 ms until 2026-12-11; results stored before then used 64 ms, which changes only runs longer than 32 ms |
| Place-back period | epoch / entries the previous epoch left (e.g. 64 ms / 1,700 with 1,700 left) | `lazy_period_ns: 0`, which is epoch / `num_hrt_entries` whatever is left |
| Geometry | DDR4, 16 banks, 128 K rows, 8 KB rows | DDR5, 64 banks, 64 K rows |

## Swap latency, measured

The paper's model has a swap of 2.7 us and an unswap-swap of 5.4 us (USIMM).
Here a swap is 256 bursts through the ordinary DRAM protocol; measured from the
plugin's own log (the decision to the last burst, `SWAP-END`):

| Swaps queued together | Episodes | Mean stall | Per swap |
|---|---|---|---|
| 1 | 559 | 2,040 ns | 2,040 ns |
| 2 | 28 | 4,196 ns | 2,098 ns |

This is shorter than the paper's 2.7 us because a DDR5 sub-channel row is half
the size of the paper's DDR4 row (64 bursts of 64 B against 128). It is longer than
the streaming time of reads alone because consecutive writes to one bank group are
spaced 16 clocks (10 ns) by the DDR5-3200AN timing, twice a read burst: 128 reads at
5 ns and 128 writes at 10 ns are 1.92 us before the row opens.

## Deviations

| Paper | Here | Consequence |
|---|---|---|
| Per-row swap counters in a reserved part of DRAM, with a 19-bit epoch id (future-proofing, Sec. 7). | Not modelled. | The tracker alone triggers swaps; the counters matter for the paper's security argument at very low thresholds. |
| Scale-SRS: a row whose swap count passes 3 T_S is pinned in the last-level cache. | Not modelled (it is an LLC feature, not a memory-controller plugin). | The comparison with Scale-SRS is not made. |
| Swap and place-back buffers: 1 KB swap buffer, 8 KB place-back buffer per bank. | The data movement goes through the controller's priority queue. | A place-back costs a swap's traffic; the buffers' size is not modelled. |
| A place-back moves a row home and parks the row it displaces in the place-back buffer; the next place-back takes that row home, so a chain unwinds one row per operation (Fig. 8). | One place-back is a swap of two physical rows: the row goes home and the row that was at its home takes its old place. That row's new entry is locked for the rest of the epoch (every table change locks), and the next place-back picks any unlocked entry at random. | A chain shrinks by at least one entry per place-back, but the row a place-back moves cannot follow until the next epoch, so a chain can take several epochs to drain. |
| The tracker may be Hydra. | Misra-Gries only. | The paper's mitigation is independent of the tracker. |
| The table is updated when the swap finishes. | When it is decided. | As for RRS: only which row a probe opens in the microseconds of the swap. |
| Latent activations: each swap leaves one activation on the aggressor's original row (Sec. 5), the paper's key difference from RRS (2N + 1 over N rounds). | Measured, not assumed: the plugin logs each row's reads, writes and activations per swap, and the replay requires each swapped row to be read and written once per swap. 1,026 of 1,088 swapped rows (94%) got one activation and 62 got two (a refresh landing inside the 2 us swap closes the row). | The count per swap matches the paper's one. The N-round total is the paper's analytic result and is not measured here. |
| Place-backs are paced by what the previous epoch left: with 1,700 entries left, one every 64 ms / 1,700, so they spread over the epoch. | A fixed period, epoch / `num_hrt_entries` (the pace for a table full of previous-epoch entries), one place-back per bank per period, all banks on the same tick. | The entries an epoch leaves go back in a burst at the start of the next one, and the 64 banks' place-backs arrive together: up to 64 x 256 requests at once. `send_row` throws if the controller's priority queue refuses one; the controller this config uses (`BHDRAMController`) leaves the queue unbounded, so the throw is unreachable here and only guards a bounded controller. What the bursts do to the covert channel is below. |
| A full table of locked entries is not discussed (the table is sized so it cannot happen). | `activate()` throws and the simulation stops. | Reachable only with a table smaller than the rule above, which is how the first small test configurations failed. |
| A swap that finds the table full is not discussed. | `activate()` first places back unlocked entries (the eager fallback). If that moves the triggering row (it is placed back itself, or it sits at the home of a row that is), the swap still acts on the physical row the activation hit, so it moves whichever row is there now: an innocent row is swapped and the hot row stays where the place-back put it, unlocked. Not fixed. | Not reached in the threshold sweeps as they ran with the 64 ms epoch: a swap displaces at most two rows, and the busiest run (T_S 800) made 1,453 swaps, at most 2,906 displaced rows against a table of 3,414. The tables are now half that size (1,708 rows at T_S 800), which that bound no longer covers, so the plugin counts these place-backs (`srs_num_eager_placebacks`); the next run of the sweeps shows whether any happen. A smaller table can reach it; the `tests/harness/srs_core.cc` harness shows it with a 16-row bank and a 4-entry table (swap a row, end the epoch, trigger it again). RRS avoids it by never evicting a row its tracker holds. |
| DDR4 and USIMM. | DDR5 and Ramulator2. | See the geometry row. |

### Place-back bursts in the covert channel

In the scaled threshold sweep (`srs_low_threshold_scaled`) the attack's window
is 400 ns x T_S and the tracker holds (epoch / tRC) / T_S entries, so the
fixed place-back period (epoch / `num_hrt_entries`, about tRC x T_S) grows with
T_S exactly as the window does: a window in a burst holds about 8.5
place-backs (400 ns / tRC) at every T_S, whatever the epoch. A place-back
stalls the channel like a swap (about 2 us, above the `srs_low` receiver's
1.5 us floor), so a window in a burst reads as a 1 whatever was sent. With the
earlier 64 ms epoch (and trackers sized for it), runs at T_S 200 and above
lasted longer than an epoch, and in their idle runs (0x00, no noise) the only
errors were false 1s, about one per window of a burst:

| T_S | Place-backs | False 1s in 800 bits (BER) | Place-backs / 8.5 |
|---|---|---|---|
| 200 | 43 | 4 (0.005) | 5 |
| 400 | 104 | 13 (0.016) | 12 |
| 800 | 169 | 22 (0.028) | 20 |

With the 32 ms epoch the pace is the same, but runs at T_S 100 and above cross
a boundary, and a run has twice as many bursts, each about half as long, so
the false 1s should still be about place-backs / 8.5; that is not yet
measured. RRS has no place-backs and read the same runs without error. How the
paper's pacing would compare is not measured.

## Does the attack work?

The noise sweep (`srs_threshold`: four data patterns of 100 bytes, baseline and
three noise rates), run with RRS's receiver unchanged, gives a mean BER of exactly
0.5000 in every cell at T_S 40 and 50 (the receiver reads all zeros: BER 0 for
0x00, 0.5 for 0x55 and 0xAA, 1 for 0xFF). **That is not a closed channel**: the RRS receiver
counts only latencies above a 3,000 ns floor, and SRS's swaps are always single,
each stalling the channel for about 2,040 ns, under the floor. RRS passes it
because its re-swaps queue two or three swaps together (4 to 6 us). The check the
project asks for before believing a closed channel is to look at what the decoder
can see, and with the floor lowered to 1,500 ns it sees a channel.

`srs_low` is that receiver as a tracked attack variant (the floor is a build
constant, `RRS_SWAP_CAP_NS=1500`; the sender and everything else are the same).
`srs_low_threshold` (four patterns, baseline and three noise rates) and
`srs_low_wide` (eight more patterns, 0x0F, 0xF0, 0x33, 0xCC, 0x01, 0x80, 0x7E,
0x81, at T_S 50):

| T_S | Patterns | Baseline BER | Baseline capacity | Noise BER | Noise capacity |
|---|---|---|---|---|---|
| 40 | 4 | 0.212 | 12.4 Kbps | 0.208 | 12.8 Kbps |
| 50 | 4 | 0.146 | 19.5 Kbps | 0.159 | 18.0 Kbps |
| 50 | 8 more | 0.133 | 21.3 Kbps | 0.137 | 20.7 Kbps |
| 50 | all 12 | 0.137 | 20.7 Kbps | 0.144 | 19.8 Kbps |

The channel is the same size with and without noise, and it is open for every
pattern (the four-pattern BERs at T_S 50 are 0.000 for 0x00, 0.244 for 0x55 and
0xAA, and 0.096 for 0xFF). For comparison, RRS under its own receiver at T_S 50
over the same twelve patterns is 12.8 Kbps without noise and 5.1 Kbps with
(`docs/fidelity/rrs.md`): a swap-only defense leaks more through its stall than the
swap-unswap design does, to a receiver built for it. (Rates are capacity of a raw
48.7 Kbps; "noise" is the mean over three noise rates; the lowered-floor receiver
is a different attack from the one the report used, so these are not comparable
with the report's RRS row.)

## What a swap does to a row

`srs_audit_max_row` is the most activations any physical row received in an epoch,
swap traffic included, counted independently of the tracker. The plugin also counts
disagreements between the address mapper's table and the core's after every change
(`srs_table_mismatches`, required to be 0 and 0 in every traced run).

## A long worst-case hammer, audited

This section needs programs and a document that are not in this branch:
`attacks/audit` comes with the PRAC and DREAM-R fidelity branches, and the RRS
figure it compares with (`docs/fidelity/rrs.md`) comes with the RRS one. Once
those are merged, a run is the proof-of-concept simulation with the audit
programs, for example (`audit` is the attack directory; N is the number of rows
hammered, see the programs' options)

```
uv run python -m leakyhammer.experiments.poc.main --defense srs   # attacks/audit sources, tables sized for T_S 50
```

and the plugin's `srs_audit_max_row` and `srs_audit_max_victim` statistics are
read from the simulator's stats.

`attacks/audit` hammers N rows of one bank for 900,000 accesses on two cores
(about 240 ms, three to four of the 64 ms epochs then used), with the tables sized for T_S 50. The
plugin counts activations of each physical row independently of its tracker
(`srs_audit_max_row`, `srs_audit_max_victim`):

| Rows hammered | Swaps | Most activations of one physical row | Most on one victim row |
|---|---|---|---|
| 1 | 35,997 | 104 | 156 |
| 2 | 35,991 | 55 | 110 |
| 8 | 35,976 | 104 | 156 |
| 64 | 35,712 | 104 | 154 |

The same hammer on RRS reaches 8,731 on one row (`docs/fidelity/rrs.md`), because
re-swaps keep activating the pair's home rows; SRS never swaps a pair back
inside an epoch, so the count stays at about two swap intervals. This is the
property the SRS paper claims over RRS and the model shows it. The peak is about two to three times T_S; why it is not exactly T_S
(swap traffic and the swap's own latency window) was not decomposed, and the
paper's safe margin was not checked against it.

## Do the tests notice a broken core?

`tools/mutate tests/mutants/srs_core.yaml` applies 12 deliberate bugs to
`srs_core.h` one at a time (a swap at every activation past the threshold, a partner
that may be tracked or displaced, swapped rows not locked, an epoch that does not unlock,
a place-back that takes locked rows, a swap that moves only one row, no room check, a
tracker that counts the physical row, a spillover that never grows or replaces the wrong
entry, a lazy place-back that skips the last bank) and requires
`tests/test_srs_core.py` to fail on each. The first run killed 8 of 14. The
six survivors were a swap that must follow the hot row, the three partner exclusions
and the tracker's key (these needed tests that follow one row through its swaps and
a tiny bank where an excluded row is likely to be drawn), and a duplicate erase that
did nothing, which was removed. One more change is not listed because it changes
nothing: dropping the partner-differs-from-the-row test, which the other exclusions
already guarantee. All 12 listed mutants are killed. The plugin's adapter has its own list
(`tests/mutants/srs.yaml`, built into the simulator one at a time: the mapper's table
not mirrored on insert or on removal, an epoch that does not clear the tracker, rows of
twice the bursts, swap data to the wrong rows or bank, the tracker's key logged wrongly);
all 7 are killed.

## What is not shown

- **The security result** (time to break above 2 years at T_RH 4,800, against
  4 hours for RRS) and its analytic model (Eq. 1 to 11).
- **Performance** (Fig. 12; the paper's 0.7% Scale-SRS slowdown).
- **Mutation testing of the replay itself.** The core and the plugin's adapter are
  mutation-tested (above); the replay checker is exercised on synthetic good and
  bad logs (`tests/test_srs_trace.py`).

## Reproducing

```
uv run pytest tests/test_srs_core.py tests/test_srs_trace.py   # 28 tests, seconds
uv run pytest tests/integration/test_srs.py                                # 3 simulator runs, ~25 s
uv run python -m leakyhammer.experiments.noise_sweep.run --config srs_threshold -j 32
uv run python -m leakyhammer.experiments.noise_sweep.run --config srs_low_threshold -j 32
uv run python -m leakyhammer.experiments.noise_sweep.run --config srs_low_wide -j 32
```

SRS has no attack of its own: `defenses.py` runs RRS's programs under it
(`attack_dir="rrs"`). The traced runs are the proof of concept with `debug` on:
the tracked configuration, and two with a low threshold, a small tracker and
short epochs and place-back periods. The simulator's output and the guest's
share one stream, so a log line is occasionally cut in half; the replay treats a
missing line as a missing line, and the tests compare counts with the plugin's
own stats (`srs_num_swaps`, `srs_num_placebacks`, and `srs_num_eager_placebacks`, which is 0 because these tables never fill).
