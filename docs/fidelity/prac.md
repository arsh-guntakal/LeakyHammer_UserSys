# PRAC: is it the specified defense?

What we model of Per Row Activation Counting, checked against what has been
published about it, with the deviations stated and each claim tied to a test or
a measurement. `docs/fidelity/tprac.md` covers TPRAC, which is built on this
model.

## Sources, and what was not read

PRAC is a feature of the JEDEC DDR5 specification (JESD79-5C, April 2024), not
a single paper. We did **not** read the JEDEC document (it is not freely
available). The description of the protocol comes from three sources that quote
it:

1. Canpolat et al., *Understanding the Security Benefits and Overheads of
   Emerging Industry Solutions to DRAM Read Disturbance* (DRAMSec 2024;
   arXiv 2406.19094v3). It analyses PRAC and open-sources an implementation in
   Ramulator 2.0. Its timing deltas and ABO parameters are used below.
2. Woo et al., the TPRAC paper (ISCA 2025; arXiv 2505.10111v3), Sec. 2.3, Table 1
   (ABO parameters) and Table 3 (simulated timings).
3. The TPRAC authors' artifact (`STAR-Laboratory/PRAC_TC_ISCA25`), read from the
   repository: its `DDR5-PRAC.cpp` and its Ramulator configurations.

The two papers were read from arXiv HTML through a summarizing fetch, not from
the PDFs, so section numbers and figures should be checked against the PDFs
before the appendix quotes them. The model's code comments cite "Table 343
JEDEC 79-5C_v1.30" for its timings; we have not checked that table, but its
values agree with both papers.

## Mechanism

| Specified behavior | Model | Evidence |
|---|---|---|
| Each row has an activation counter, incremented on every activation (the spec does it as a read-modify-write while the row precharges). | `PRAC::PerBankCounters::process_act` increments a per-row counter (sparse, per bank) on every ACT command. The increment is at the ACT, not the PRE. | Every logged ACT counts one more than the row's previous count. |
| When a counter reaches the back-off threshold N_BO, the device asserts Alert. | `process_act` marks the bank critical at `count >= abo_threshold`; the state machine asserts `ALERT_N` on the next tick. | `test_alert_fires_when_a_counter_reaches_the_threshold`: at thresholds 128 and 64 the first alert follows the activation that makes a count exactly N_BO, no row was higher before, and every later alert has a trigger of at least N_BO. |
| No alert while counters stay below N_BO. | Same. | `test_no_alert_while_every_counter_is_below_the_threshold`: with N_BO above anything reached, the same attack raises 0 alerts although rows reach 3,266 activations. |
| After the alert the controller may keep working for ABO_ACT: up to 3 activations, up to 180 ns (Table 1). | `abo_act_ns: 180` (288 clocks). The scheduler refuses any command that could not finish, with its closing precharge, before the recovery starts. | `test_each_back_off_follows_the_protocol`: the recovery starts exactly 288 clocks (180 ns) after the alert, and never more than 3 activations fit in the window. In the proof of concept none do (0 in all 18). |
| The recovery issues N_mit RFMab commands (1, 2 or 4; PRAC-4 is the JEDEC default), each blocking the channel for tRFMab = 350 ns. | `abo_recovery_refs: 4`; a PREA and four RFMab are queued for every rank. `nRFM1` is 560 clocks = 350 ns. | Same test: 256 mitigations per recovery (4 RFMs x 64 banks), and the recovery lasts at least 4 x 560 clocks. |
| An RFM mitigates the row with the maximum count in each bank (the spec leaves the queue to the vendor, but the papers assume this) and resets its counter. | `process_rfm` takes the maximum-count row of the bank and resets it. | `test_every_mitigation_takes_the_hottest_row_and_resets_it`: all 4,607 mitigations in a run, none violating the rule; 205 were on rows with count above 1. `test_each_back_off_follows_the_protocol`: the alerting row is among the rows each recovery mitigates. |
| After the recovery, a new alert needs ABO_Delay more activations, equal to N_mit (Table 1, footnote 3 of the first paper). | `abo_delay_acts: 4`. | Same test: every delay lasts exactly 4 activations. |
| One RFM refreshes four victim rows. | Not modeled; only the counter reset and the rank's stall. | See deviations. |

An alert stalls every rank of the channel in this model (a PREA and the RFMs to
each rank). The TPRAC paper says the same: an RFMab stalls "all memory requests
to the affected channel" and "blocks the entire DRAM channel for 350ns" (Sec. 3.1
and 7.2), so a receiver in another bank of the module sees it. The other paper's
attack-rate formula says "block a DRAM bank", which describes the bank that
raised the alert and not the RFMab's reach. The LeakyHammer attack depends on
the channel-wide stall.

## Parameters

| Parameter | Specified | Model |
|---|---|---|
| N_BO | a fraction (70 to 100%) of the RowHammer threshold | 995 (`abo_threshold`), for a RowHammer threshold of 1,024; see below |
| ABO_ACT | 3 activations, 180 ns | 180 ns, as a scheduler constraint |
| N_mit (PRAC-N) | 1, 2 or 4 | 4 |
| ABO_Delay | equal to N_mit | 4 |
| tRFMab | 350 ns | 350 ns (560 clocks of 0.625 ns) |

### Why N_BO is 995

We model a RowHammer threshold T_RH of 1,024: the default of the TPRAC paper,
which sweeps 128 to 4,096, and the "1K" modern chip of the Canpolat et al.
analysis (whose chips run from 10K down to 1K today and 128, 64 and 20 in the
future; the DREAM paper uses 500 to 4,000 and RRS and SRS 4,800). N_BO has to
sit below T_RH, because a row keeps gaining activations after the alert: in
the Canpolat analysis a row can gain 19 beyond the threshold with PRAC-4. The
TPRAC authors' artifact pairs T_RH 1,024 with N_BO 995 (a margin of 29), and
so does this model, which keeps PRAC and TPRAC comparable. Before this the
tracked value was 128, which corresponded to no stated T_RH, and the attack
window was 25 us; a sender needs about 43 us to reach 995, so PRAC and TPRAC
are now attacked with a 100 us window (`prac_w25` keeps the old one). Numbers
in this document and in `docs/experiments.md` measured at 128 say so.

## Timing

PRAC changes the row cycle. Canpolat et al. give the deltas against DDR5-3200AN:
tRP +21 ns, tRAS -16 ns, tRTP -2.5 ns, tWR -20 ns, tRC +5 ns. The TPRAC paper's
Table 3 gives the resulting values: tRAS 16, tRP 36, tRTP 5, tWR 10, tRC 52 ns.

The model used to apply them as `max(PRAC value, speed bin's value)`, so only the
two *increases* took effect and tRAS, tWR and tRTP stayed at the speed bin's longer
values: a row cycle (tRAS + tRP) of 68.75 ns, 32% longer than the spec's. The TPRAC
authors' own `DDR5-PRAC.cpp` assigns the values; the model now does too. Every run
prints the timings it ended up with (`parse_dram_timings`):

| | Speed bin | PRAC spec | Before | Now (measured) |
|---|---|---|---|---|
| tRAS | 32.5 ns | 16 ns | 32.5 ns (52 clocks) | 16.25 ns (26 clocks) |
| tRP | 15 ns | 36 ns | 36.25 ns (58) | 36.25 ns (58) |
| tRTP | 7.5 ns | 5 ns | 7.5 ns (12) | 5 ns (8) |
| tWR | 30 ns | 10 ns | 30 ns (48) | 10 ns (16) |
| Row cycle (tRAS + tRP) | 47.5 ns | 52 ns | 68.75 ns | 52.5 ns |

`test_shortened_timings_reach_the_spec_values` checks the three that were wrong
and the row cycle; `test_the_speed_bin_timings_are_what_the_control_run_uses`
keeps the old values as a control run and shows the back-off protocol is the same
under both.

**What it changed for the attack.** The proof of concept is unchanged (18 alerts,
`MICRO`, 0 errors). The noise sweep (`prac_only`: four data patterns of 100
bytes, baseline and four noise rates), before and after:

| | Baseline BER | Baseline capacity | Noise BER | Noise capacity |
|---|---|---|---|---|
| Before (long row cycle) | 0.036 | 30.4 Kbps | 0.169 | 13.5 Kbps |
| After (spec timings) | 0.036 | 30.4 Kbps | 0.075 | 24.0 Kbps |

Without noise nothing moves. With noise the channel is clearer; I did not isolate
why (four patterns, one noise-rate set). The report's PRAC noise numbers
(13.5 Kbps) were measured with the long row cycle.

## A long worst-case hammer, audited

The plugin records the most activations any row had received since its last
mitigation (`prac_peak_count`). A guest program that hammers N rows of one bank
round-robin (`attacks/audit`, 900,000 accesses, 134 ms: four refresh windows, so
the 32 ms counter reset happens several times) with N_BO 128 gives:

| Rows hammered | Back-offs | Peak count of one row |
|---|---|---|
| 2 | 3,527 | 128 |
| 16 | 3,516 | 129 |
| 128 | 3,456 | 129 |

The peak is N_BO or N_BO + 1, never more, so the counter bound the protocol is
for holds in this model against this attacker. (The specification allows up to
three activations inside the 180 ns alert window; this attacker's accesses are a
flush-and-load round trip apart, so it gets at most one in. An attacker that
issues several at once is not tested here.)

## Deviations, on purpose or inherited

| Specified | Here | Consequence |
|---|---|---|
| Counters reset every tREFW (32 ms): the TPRAC paper's evaluation default; the first paper does not describe a reset. | Every counter clears once per `reset_period_ns` (32 ms, new; it never reset before). | None for runs shorter than tREFW, which is every attack run here; only the long audit above spans several windows. |
| The counter is read-modify-written at precharge. | Incremented at the ACT. | A shift of one tRAS in when a count is reached. |
| An RFM refreshes four victim rows. | Only the counter reset and the stall. | The receiver sees the stall, not the rows refreshed. |
| The spec lets the controller use up to 3 activations in the ABO window. | The scheduler refuses any command that cannot finish before the recovery, which leaves 0 in the proof of concept. | Fewer activations leak into the window than the spec allows; the controller design matches the first paper's ("delay requests that cannot be served within the window"). |
| `random_reset` | Available (random initial counters); off in the tracked config. | None. |

## What is not shown

- **The security guarantee.** Nothing here shows PRAC prevents bit flips, only
  that its counters, alert and recovery behave as described.
- **The spec itself.** Not read; see above.
- **Mutation testing of the PRAC plugin.** The parsers are tested on good and bad
  synthetic traces; a deliberately broken plugin was not built.

## Reproducing

```
uv run pytest tests/test_prac.py     # 5 unit tests, then 4 simulator runs (~1 min)
```

The runs are the PRAC proof of concept with the plugin's `debug: true` at
thresholds 128 and 64, at a threshold nothing reaches, and with the spec's
timings. The simulator and the guest share one output stream, so a log line is
sometimes cut in half; the replay treats counts it reads as lower bounds and
flags only what they prove.
