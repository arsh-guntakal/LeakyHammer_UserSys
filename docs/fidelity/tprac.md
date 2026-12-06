# TPRAC: is it the paper's defense?

What we implemented, line by line against the paper, what we deliberately left
out, and which tests show the code does what the paper says. The defense is
from *When Mitigations Backfire: Timing Channel Attacks and Defense for
PRAC-Based RowHammer Mitigations* (Woo, Qu, Saileshwar and Nair, ISCA 2025;
arXiv 2505.10111v3). `docs/tprac.md` covers how it is attacked and what the
attack measured; this file covers only fidelity.

**Provenance of the paper's numbers.** First read from the arXiv v3 HTML
through a summarizing fetch, then checked against the text of the paper's PDF
(`/app/papers/tprac.pdf`). Every paper number and section reference below was
found in the PDF; what was checked, and the corrections the check made, are
listed under "Checked against the PDF". The artifact numbers
(`STAR-Laboratory/PRAC_TC_ISCA25`) were read from the repository's files
directly and are not in the PDF.

## Mechanism

| Paper | Code | Evidence |
|---|---|---|
| TB-RFMs are RFMab commands issued at fixed intervals, "independent of memory activity" (Sec. 4). | `tprac.cpp` `update()` sends one RFMab per rank when `m_clk == m_next_rfm_clk`, then adds one window. It reads no request or counter. | `test_rfms_are_periodic_whatever_the_activations`: every logged RFM is on `first + k * window`, both ranks at once, in a run where the sender hammers. |
| The TB-Window is the interval between consecutive TB-RFMs (Sec. 4). | `tb_rfm_window_ns`, converted with the DRAM clock: 3900 ns is 6240 clocks, 6070 ns is 9712. | Same test, at two windows (3900 ns, and 6070 ns, which is not a multiple of tREFI). |
| An RFMab stalls all requests to the channel for tRFMab = 350 ns (Sec. 2.3, 3.1; Table 3). | The DDR5 model's `nRFM1` is 560 clocks of 0.625 ns. The first RFM is placed at `window - nRFM1`, so it ends with its window, as in the authors' plugin. | The same test asserts `window_clk - first_clk` is 350 ns. (`docs/tprac.md` used to say 295 ns; that was wrong.) |
| Each RFM mitigates "the most frequently activated row in each DRAM bank", kept in a single-entry queue (Sec. 4.1), whether or not it reached the back-off threshold. | PRAC's `process_rfm` takes the bank's row with the maximum counter and resets it, on any RFMab it sees. TPRAC adds no queue of its own. | `test_each_rfm_mitigates_the_hottest_row_of_every_bank` replays PRAC's trace: 20,523 mitigations (32 banks x 644 RFMs is 20,608; 80 more are banks with nothing to mitigate, and the rest are lines cut by guest output), each on a count equal to the bank's maximum, each followed by a count of 1. 341 of them were on rows the attacker had hammered. |
| TB-RFMs keep counters below N_BO, so back-offs do not occur (Sec. 4). The paper does not describe what happens if one does. | The PRAC plugin is unchanged and still raises an ABO if a counter reaches `abo_threshold`. | `test_timing_based_rfms_replace_the_attacker_triggered_back_off`: the same run raises 18 ABOs with no RFM in the window and 0 with an RFM every 3900 ns. |
| The window is one 24-bit register (Sec. 6.8). | An `int` parameter. | Not applicable. |
| An RFMab reaches every bank, so a round of TB-RFMs mitigates all of them (Sec. 4). | The plugin sends one RFMab per rank. | `test_every_round_mitigates_every_bank_of_both_ranks` groups PRAC's per-bank RFM lines by the round that caused them: 322 rounds, 320 with all 64 banks (2 ranks x 32) and 2 with 63 (a line cut by guest output), none before the first round. |
| TPRAC disables RFM postponing (Sec. 4). | The RFMs go through `priority_send`, like refreshes, and the plugin has no postponing logic. | Not tested separately; the periodic test fails if an RFM is delayed past its clock. |

## Parameters

| Parameter | Paper | Authors' artifact | This repository |
|---|---|---|---|
| Window at N_RH 1024 | about 6.2 us (1.6 tREFI) | `TB_RFM_window: 6070`, `abo_threshold: 995` | 3900 ns, `abo_threshold: 128` |
| Window at N_RH 512 | about 0.8 tREFI with counter reset, 0.6 tREFI without (Sec. 4.3; 3.1 us for 0.8, computed from 0.8 x 3.9 us) | 2898, 481 | not run |
| Window at N_RH 256 / 128 | 4.3x / 6.4x more frequent TB-RFMs than at 1024 (Sec. 6.5), so about 1.4 us and 1.0 us (derived) | 1442 / 974, with N_BO 222 / 80 | not run |
| Plugin default | not a paper parameter | `TB_RFM_window` default 3900 | 3900 (`tb_rfm_window_ns`) |

**The repository's pairing (3900 ns with N_BO 128) is not one the paper or the
artifact evaluates.** 3900 ns is the authors' plugin's default value, which
earlier documents here called "the paper's default". The paper chooses the
window from the worst-case (feinting) analysis for each threshold; for N_BO 128
that window is shorter than 3900 ns. So what the attack results show is that
*this* attacker (one row, hammered to the back-off threshold) loses its channel
at 3900 ns and shorter. They do not show that the configuration is secure
against the paper's worst-case attacker, and the appendix should not say so.

The 6070 ns run (the artifact's window for N_RH 1024; the paper says 1.6
tREFI, 6.2 us) is also ABO-free here (`traced.paper`: 412 RFMs, 0 ABOs), but
with N_BO 128 rather than 995, so it is a different pairing again. The next
section runs the artifact's actual pairings.

## The artifact's pairings, measured

`poc --config tprac_paper` runs the proof of concept (40 bits of `MICRO`, no
noise) at each (window, N_BO) pair of the artifact, beside a control at the
same N_BO whose 100 ms window fires no RFM. The N_BO is set with the override
`PRAC.abo_threshold`; the attack programs are PRAC's, unchanged.

| N_RH | N_BO | Control: ABOs, decoded, errors | Window (ns) | TPRAC: ABOs, RFMs, decoded, errors |
|---|---|---|---|---|
| 1024 | 995 | 3, `?????`, 15 | 6070 | 0, 412, `X??jK`, 14 |
| 512 | 481 | 5, `?????`, 13 | 2898 | 0, 866, `???s?`, 11 |
| 256 | 222 | 10, `??BB?`, 10 | 1442 | 0, 1744, `???v?`, 19 |
| 128 | 80 | 18, `MICRO`, 0 | 974 | 0, 2584, `?_??_`, 18 |

- **TPRAC raises no ABO at any of the four pairings.** Its RFMs keep every
  counter below N_BO against this attacker, as the paper says they should.
- **The control shows the attack itself weakens as N_BO grows.** The sender
  hammers for one 24.5 us window, so at N_BO 995 it reaches the threshold in
  only 3 of the 18 windows where it sends a 1, and even the control does not
  decode. Only at N_BO 80 is the control a working channel (18 ABOs, exact
  decode). For the three higher thresholds the zero-ABO result therefore shows
  that TPRAC added no channel, not that it closed one; an attacker with longer
  windows would be needed to show the latter.
- The decoded text of the TPRAC runs is noise (11 to 19 of 40 bits wrong), not
  a leak: with no ABO the receiver sees only periodic RFMs.
- These are single 40-bit transmissions, like `tprac_window`.

## Mutation testing

`tests/test_tprac.py` was run against twelve deliberately broken builds, one
change each, to see that its checks fail when the plugin is wrong. The edits
were made to a scratch copy of `tprac.cpp` (and, for the last three, of PRAC's
`process_rfm`, where the mitigation lives) and reverted after each build. All
twelve were caught. "periodic" is
`test_rfms_are_periodic_whatever_the_activations` (both windows), "hottest" is
`test_each_rfm_mitigates_the_hottest_row_of_every_bank`, "rounds" is
`test_every_round_mitigates_every_bank_of_both_ranks`, and "back-off" is
`test_timing_based_rfms_replace_the_attacker_triggered_back_off`.

| Mutant | Failed tests |
|---|---|
| Period doubled (`+= 2 * window`) | periodic, hottest |
| Window converted to clocks at half the value | periodic, hottest |
| First RFM at the window, not window minus tRFM | periodic |
| RFM sent to rank 0 only | all four |
| Both RFMs addressed to rank 0 | hottest, rounds, back-off |
| RFM only when a request is in the queue at that clock | all four |
| `tprac_num_tb_rfm` never incremented | periodic, hottest, rounds |
| `RFMsb` instead of `RFMab` | hottest |
| All-bank refresh instead of an RFM | hottest, rounds, back-off |
| PRAC mitigates the coldest row | hottest, back-off |
| PRAC does not reset the mitigated counter | hottest, back-off |
| PRAC resets the counter to 1, not 0 | hottest |

`rounds` is redundant on these twelve (every mutant it catches is also caught
by `hottest`); it checks the plugins' own trace lines and names the failure (a
bank missing from a round). The `RFMsb` mutant, which mitigates fewer banks
per RFM, is caught only by the count in `hottest`, since the log still shows
every bank in each round. Mutants of the tests' own tolerances (the 1% and 5%
allowances for lines cut by guest output) were not tried.

## At the paper's pairings, against the same attack

The paper picks the window from the back-off threshold: TB-Window 6,070, 2,898,
1,442 and 974 ns with N_BO 995, 481, 222 and 80. Each cell is the proof-of-concept
attack (25 us window, `tprac_paper` config), four patterns (0x00, 0x55, 0xAA,
0xFF), no noise. "Decoded 1s" is the fraction of 1s the receiver decoded, for
sent 0x00 / 0x55 / 0xFF.

| N_BO | PRAC BER (capacity) | TPRAC window | TPRAC BER (capacity) | TPRAC decoded 1s |
|---|---|---|---|---|
| 995 | 0.427 (0.6 Kbps) | 6070 ns | 0.357 (2.3 Kbps) | 0.19 / 0.31 / 0.47 |
| 481 | 0.343 (2.8 Kbps) | 2898 ns | 0.286 (5.3 Kbps) | 0.38 / 0.58 / 0.81 |
| 222 | 0.270 (6.2 Kbps) | 1442 ns | 0.381 (1.6 Kbps) | 0.68 / 0.79 / 0.92 |
| 80 | 0.050 (27.8 Kbps) | 974 ns | 0.465 (0.1 Kbps) | 0.91 / 0.95 / 0.98 |

Reading it, claiming no more than four patterns per cell support:

- **The back-off is gone.** Every TPRAC run has 0 back-offs. PRAC's channel is
  open at N_BO 80 (BER 0.05), partly open at 222, and limited by the attack at
  995 (a sender cannot reach the threshold inside 25 us).
- **A load-dependent signal remains.** For sent 0x00 / 0x55 / 0xFF the decoded
  fraction of 1s rises with the sender's 1s at every pairing, but the decoder is
  calibrated for PRAC's back-off, so BER is not a good measure of what a receiver
  that knew TPRAC could extract. At the shorter windows the receiver decodes
  almost everything as 1 (0.91 to 0.98 at 974 ns): BER 0.465 there is saturation,
  not a closed channel.
- **Contention alone gives no signal.** A control (PRAC with N_BO 1,000,000, so
  the defense never acts, 12 patterns, `prac_control` config) decodes 0.00 ones
  at both window lengths (BER 0.438, the fraction of sent 1s). The remainder
  under TPRAC therefore comes from the periodic RFMs, not from memory traffic.

With a 100 us window (`prac_long_window` config, four patterns; the raw rate is
9.8 Kbps, a quarter of the 25 us window's 39.0):

| Configuration | BER | Capacity | Decoded 1s, sent 0x00 / 0xFF |
|---|---|---|---|
| PRAC, N_BO 481 | 0.035 | 7.6 Kbps | 0.14 / 1.00 |
| PRAC, N_BO 995 | 0.268 | 1.6 Kbps | 0.07 / 0.50 |
| TPRAC 2898 ns, N_BO 481 | 0.425 | 0.2 Kbps | 0.84 / 0.99 |
| TPRAC 6070 ns, N_BO 995 | 0.315 | 1.0 Kbps | 0.54 / 0.91 |

So with an attack window long enough for PRAC to work at the paper's thresholds,
TPRAC at the N_RH 512 pairing cuts the back-off channel from 7.6 to 0.2 Kbps.
Whether a receiver built for TPRAC's stalls recovers the load-dependent
remainder was not tested.

## Deviations, on purpose

| Paper or artifact | Here | Why it does not matter for the channel |
|---|---|---|
| The underlying PRAC is QPRAC with opportunistic mitigation, one RFM per alert (PRAC-1: `abo_delay_acts 1`, `abo_recovery_refs 1`). | The LeakyHammer artifact's PRAC: `abo_delay_acts 4`, `abo_recovery_refs 4`, a back-off of about 1.4 us. | PRAC is deliberately unchanged so TPRAC differs from PRAC only by the periodic RFMs; the control run (no RFM in the window) reproduces PRAC's results exactly. Absolute ABO latencies differ from the paper's. |
| A mitigation refreshes four victim rows and issues one aggressor ACT to reset the counter (Sec. 6.7). | Counter reset only. The stall is the RFM's tRFM. | The receiver sees the stall, not the rows refreshed. |
| Targeted refresh (TREF) can stand in for a TB-RFM in some intervals (Sec. 4.3). | Not modeled; the authors' plugin has it, and their TPRAC configurations leave it off. | The paper's default result is "without TREF". |
| `rfm_type` selects RFMab, RFMsb or RFMpb. | RFMab only. | RFMab is the default in every TPRAC configuration of the artifact. |
| Four ranks of 32 Gb DDR5-8000B (the paper's system table, and the artifact). | Two ranks of 16 Gb DDR5-3200AN. | Rank count does not change the schedule; the test checks both ranks fire together. |
| The queue replaces its entry when a row's count exceeds the entry's (Sec. 4.1), so on a tie the earlier row stays. | PRAC takes `max_element` over the bank's counters at RFM time, so on a tie the first in map order wins. | Which of two equally hot rows is mitigated cannot change the timing the receiver sees. |

## What is not shown

- **The security bound.** We do not reproduce the feinting analysis (the paper's
  worst-case activations to a target row, T_MAX) or its per-threshold windows.
  We use the artifact's windows as the reference.
- **A many-row attacker** against any window. The sender here hammers one row.
- **A channel closed at the artifact's higher thresholds.** The attack does not
  open one at N_BO 995, 481 or 222 (see above).
- **Performance.** The paper reports 3.4% average slowdown at N_RH 1024 (8.3%
  worst, on 433.milc). `spec_slowdown` measures TPRAC but at this repository's
  pairing, so it is not that number.

## Reproducing

```
uv run tools/compile-attacks tprac            # TPRAC's programs (PRAC's sources)
uv run pytest tests/test_tprac.py             # 8 unit tests, then 5 tests on 3 simulator runs (~2 min)
uv run python -m leakyhammer.experiments.poc.run --config tprac_paper   # the artifact's pairings, 8 runs
```

The simulator-level tests run the TPRAC proof of concept three times with the
plugin's `debug: true`: window 3900 ns (also with PRAC's debug output on, about
0.9 MB of log), window 6070 ns, and a 100 ms window that fires no RFM. The
simulator's output and the guest's share one stream, so a log line is
occasionally cut in half; the tests count that against a plugin counter that
cannot be corrupted (`tprac_num_tb_rfm`) rather than assuming every line
survived.

## Checked against the PDF

Found in the text of `/app/papers/tprac.pdf`:

- TB-RFMs are RFMab commands at fixed intervals, independent of memory
  activity (Sec. 4), and the window is held in one register (Sec. 4), 24 bits
  wide (Sec. 6.8).
- tRFMab is 350 ns (Sec. 2.3, 3.1 and the system table), blocking all banks.
- The queue is single-entry per bank, keeps the most frequently activated row,
  and an RFM mitigates it whether or not it crossed N_BO (Sec. 4.1); a
  mitigation is four victim refreshes and one aggressor activation (Sec. 2.3,
  6.7).
- 3.4% average slowdown at N_RH 1024 from one TB-RFM per 1.6 tREFI (6.2 us),
  worst case 8.3% on 433.milc (Sec. 6.2).
- Slowdowns of 6.5%, 14.1% and 22.6% at N_RH 512, 256 and 128, from 4.3x and
  6.4x more frequent TB-RFMs at 256 and 128 (Sec. 6.5).
- At N_RH 512 the window is about 0.8 tREFI with counter reset and 0.6 without
  (Sec. 4.3).
- The underlying PRAC is QPRAC; the evaluated system has four ranks of 32 Gb
  DDR5-8000B (system table); the paper disables RFM postponing (Sec. 4).

Corrected because of the check:

- The window at N_RH 512 is for counter reset; without it the paper says 0.6
  tREFI.
- tRFMab is in Sec. 2.3 and 3.1, not 7.2.
- The paper gives no windows in nanoseconds at 256 and 128, only the 4.3x and
  6.4x ratios; the 1.4 us and 1.0 us here are derived.
- The paper's system has four ranks of 32 Gb DDR5-8000B; the doc had listed
  the four ranks as the artifact's alone.

Not in the PDF, so not checked here: the artifact's windows and N_BO values
(read from its configuration files).
