# DREAM-R: is it the paper's defense?

DREAM-R did not exist in this repository; this branch implements it and checks
it against the paper. The defense is from *DREAM: Enabling Low-Overhead
Rowhammer Mitigation via Directed Refresh Management* (Taneja and Qureshi,
ISCA 2025), Sec. 4 and Appendix E, read from the PDF. DREAM-C, the paper's
other design, is `docs/fidelity/dream-c.md` (on its own pull request).

DREAM-R has **no attack** here: LeakyHammer's receiver is tuned to DREAM-C's
rank-wide DRFMab and RFM's stalls, and a DRFMsb stalls 8 banks, not the
channel. The simulator runs below use the RFM attack's programs as a workload
that hammers one bank (`defenses.py`: `dream_r` borrows `attacks/rfm`).

## Mechanism

| Paper | Code | Evidence |
|---|---|---|
| Each bank has a DRFM Address Register (DAR) with a valid bit; the sampled row waits in it (Sec. 4.2). | `DreamRCore`: `dar_valid`, `dar_row` per bank. | Every unit test; the replay rebuilds each bank's DAR from the plugin's own `SAMPLE` and `DRFM` lines and finds no sample into an occupied DAR (`test_every_logged_step_follows_the_papers_rules`). |
| A DRFMsb mitigates the DARs of the 8 banks with the same index in each bank group, and empties them (Sec. 2.5, 4.1). | `fire()` visits `members(group)` (bank group x banks-per-group + index) and invalidates each. The plugin sends one DRFMsb per bank group (see "The model's DRFMsb"). | `test_a_drfm_mitigates_the_valid_dars_of_all_eight_banks_of_its_group`: 5 valid DARs of a group mitigated together, two others untouched. The log's `valid=` equals the replayed count and the plugin's `dream_r_num_drfm` is 8 per round. |
| PARA: with probability p, if the DAR is valid issue a DRFMsb, then sample the row into the DAR (Listing 1). | `Tracker::Para` branch. | `test_para_samples_one_activation_in_p_inv_on_average` (1/50 within 10%); replay: a PARA round is for a sample or ATM only. |
| MINT: a window of W activations selects one (SAN); a selection with an empty DAR is sampled into it, with a valid DAR it is kept in MC-SAR; at the window end, if MC-SAR is valid, issue a DRFMsb and sample every held row of the group into its DAR (Listing 2). | `Tracker::Mint` branch: `can`, `san`, `sar`. | `test_mint_selects_exactly_one_activation_in_every_window`, `test_mint_holds_the_second_selection_in_the_mc_sar_until_the_window_ends`, `test_mint_explicit_sampling_fills_the_dars_of_banks_holding_a_selection`; replay: 50 to 589 complete windows per run each have exactly one selection, and every MINT round is at a window end with a held row. |
| ATM: a counter per sampled row; more than ATM-TH (20) activations of it force a DRFMsb (Sec. 4.4). | `atm` per bank, checked first on each activation. | `test_atm_alone_forces_the_drfm_at_the_21st_activation`; replay: every ATM round is at the activation that takes the count to 21, and none is missed. |
| Delaying the DRFM raises the rows mitigated per DRFMsb (RLP): 7.55 for MINT, 3.23 for PARA (Table 5, Sec. 4.1). | The delayed DRFM above. | With 8 banks active in one group (`_rlp`): MINT 7.84, PARA 3.20 (4 banks: 3.94 and 2.23; 1 bank: 1.00 for both). |
| MINT keeps a per-bank recently-sampled queue (2, 3 or 6 entries for W 25, 50 or 100) and skips a selection of a row in it; entries older than 2 tREFI are dropped (Sec. 6.1). | `rmaq`, sized by that rule when `rmaq_entries: -1`. | `test_the_rate_limit_skips_a_row_sampled_within_two_trefi`; a run with W 8 and a 3-entry queue skips 126 selections, at least 90% of them for a row the replay saw sampled within the window. |
| For TRH 2000, with ATM: PARA p = 1/99, MINT W = 99 (Table 4). | `trh / 20 - 1` unless `para_p_inv`/`mint_window` is set. | `test_the_model_uses_the_papers_drfmsb_time_and_derived_parameters`. |
| A DRFMsb blocks its banks for 240 ns (Sec. 2.5). | `nDRFMsb` = 2 x BRC x 60 ns. | The same test: 384 clocks of 0.625 ns. |

## Parameters

| Parameter | Paper | This repository |
|---|---|---|
| Tracker | PARA or MINT | `tracker` (default `mint`) |
| TRH | 2000 for Table 4 | `trh: 1024`, the threshold PRAC and TPRAC use; PARA's p and MINT's W derive from it (1/50 and 50). The paper's table has 2000, so the pairing at 1024 is the plugin's rule, not the paper's. |
| ATM-TH | 20 | `atm_threshold: 20` |
| RMAQ | 2, 3, 6 for W 25, 50, 100 | `rmaq_entries: -1` applies that rule |
| Group | 8 banks with one bank index | 8 bank groups x index; 4 groups per rank |

## The model's DRFMsb

The DDR5-VRR model's DRFMsb command, which nothing used before, deadlocked the
simulation: its prerequisite waited for the banks of the same index in every bank group
to close, but the `PREsb` it issued closed only the addressed group's bank, so one row
left open in another group stopped the controller's priority queue forever. The command is
now a per-bank command (close the bank if open, then 240 ns), and DREAM-R sends one per bank
group of the round's group. The 8 banks of a group therefore start within a few clocks of
each other, not at the same instant.

## Deviations

| Paper | Here | Consequence |
|---|---|---|
| The tracker check precedes the ACT, and the DRFMsb precedes the sampled ACT. | The plugin sees the ACT as it issues; the DRFMsb is queued right behind it. | One activation per round is not delayed. |
| Pre+S writes the DAR at row closure, and explicit sampling issues a dummy ACT and Pre+S. | A row enters its DAR when its ACT is seen; the explicit samples cost no time. | No stall for the sampling commands themselves, only for the DRFMsb. |
| The DRFM refreshes the victim rows. | Only the stall. | The security guarantee is not tested. |
| An open-page row policy. | `ClosedRowPolicy` (cap 16), as every config here. | Rows close sooner than in the paper's evaluation, which changes when a row is activated again, not the algorithm. |
| A MINT window round happens when MC-SAR is valid (Listing 2). | The same, even if every DAR of the group was cleared meanwhile by an ATM round. | The round then mitigates nothing (`valid=0`); it follows the listing literally. |
| The 8 banks of a DRFMsb stall together. | Eight per-bank commands through one priority queue (the rank-level DRFMsb prerequisite is left empty). | The stalls start within a few clocks of each other, not at one instant. |
| Workloads are SPEC and GAP traces on a DDR5-6000 model. | A single-bank hammer on DDR5-3200. | RLP is checked on a synthetic multi-bank stream, not the paper's workloads. |

## Does the defense hold? A worst-case hammer, audited

The two tables below were measured at a tolerated threshold of 2000 (before the
tracked configuration moved to 1024). At 1024 the highest count of any row over
time is drawn by `row_count_timeline` (`dream-r-row-counts.pdf`): an ordinary
program and hammers of 1, 2, 16 and 256 rows, all of which stay well below
1,024.

DREAM-R is probabilistic: PARA or MINT sample a row into the DAR and a delayed
DRFMsb mitigates it, with ATM forcing the DRFMsb when the sampled row is activated
more than 20 more times. The plugin keeps an independent count of the activations
each row received since a DRFMsb last mitigated its bank's DAR row (`rh_audit.h`).
A program that hammers N rows of one bank round-robin as fast as it can
(`attacks/audit`, two cores, 120,000 activations) gives the most activations a
row had received unmitigated:

| Configuration (tolerated T_RH) | 1 row | 2 rows | 8 rows | 64 rows | 512 rows |
|---|---|---|---|---|---|
| MINT, W 99 (2000) | 796 | 610 | 749 | 719 | 118 |
| PARA, p 1/99 (2000) | 750 | 836 | 576 | 754 | 118 |
| MINT, W 24 (500) | 176 | 192 | 225 | 237 | 118 |

Every count is below the threshold the parameters are chosen for (2000 and 500).
With 512 rows no row reaches a window's selection and no mitigation is needed (118
activations each). A victim row between two hammered rows is exposed to the sum of
their counts, up to 986 at T_RH 2000.

**Long runs, across refresh windows.** The same hammer for 900,000 accesses
(106 to 121 ms of simulated time, 13,000 to 75,000 DRFMsb rounds) gives:

| Configuration (tolerated T_RH) | Rows hammered | Most activations of one row, unmitigated |
|---|---|---|
| MINT, W 99 (2000) | 1, 8 | 796, 1,064 |
| PARA, p 1/99 (2000) | 8 | 1,061 |
| MINT, W 24 (500) | 8, 64 | 276, 243 |

Still every count is below its threshold, by a factor of about two. This is a
hammer that does not adapt: the paper's bound is for an attacker who watches
which rows get mitigated, which this program cannot do, so these numbers show the
defense holding against the hammering a program can do from the guest, not that
it holds against the worst case.

The plugin never calls `RhAudit::new_window`, so the counts are not reset at refresh-window boundaries; counting across windows without a reset can only overstate what a row received within one window, so these numbers are conservative.

## A covert channel

A round's DRFMsb is issued unconditionally to every bank with the sender's bank
index, in every bank group of the rank (`dream_r.cpp`'s `update()` loops
`bg = 0..bank_groups-1` and queues a command to each, whichever bank's tracker
triggered the round), so a receiver that shares a bank index with the sender is
stalled by rounds the sender triggers, not only its own.

The first attempt at a receiver (`idle_vs_hammered`'s generic latency probe,
cycling through 128 rows of its own bank) did not show this: cycling through
many distinct rows makes every access a row miss, which drives that bank's own
MINT window to close on almost every window by itself (measured: 119 of 120
possible windows, with nothing hammered at all), leaving no room for a sender
to add more. `attacks/dream_r/` is a receiver built around this: a single probe
row, so the row policy's own cap (16 column accesses) is what paces its
activation rate, far below that self-saturating ceiling.

Measured with `noise_sweep --config dream_r_channel` (4 patterns of 100 bytes,
`dream_r.yaml`'s T_RH 1024; "noise" is the RFM noise generator's rates, reused
here since DREAM-R has none of its own):

| Pattern | Baseline BER | Noise 200 | Noise 263 | Noise 325 |
|---|---|---|---|---|
| 0x00 | 0.194 | 0.000 | 0.000 | 0.000 |
| 0x55 | 0.030 | 0.049 | 0.064 | 0.065 |
| 0xAA | 0.035 | 0.040 | 0.046 | 0.054 |
| 0xFF | 0.095 | 0.126 | 0.134 | 0.174 |
| Mean BER | 0.088 | 0.054 | 0.061 | 0.073 |
| Capacity (Kbps) | 27.2 | 33.4 | 32.0 | 29.8 |

Raw rate 47.8 Kbps throughout (for comparison: RFM is about 46.7 Kbps and PRAC
about 13.5 Kbps under the same measure). The noise capacity falls as the rate
rises, as expected, but every noise rate's capacity is *higher* than the
baseline's, because of 0x00: it has the highest baseline error (false "1"s in
quiet windows) and a perfect score under every noise rate. The threshold is
calibrated once, from an 8+8-window training preamble, and not re-calibrated
mid-message; the baseline rate it is set against (the row policy's own
periodic close) looks to drift over the baseline's longer, quieter run in a way
the noise runs' extra background traffic happens to counteract. This reads as
a receiver design weakness (a single calibration point against a rate that can
drift), not a property of the defense, and is not explained further here.

`latency_histogram --config default` (`dream_r_channel[overlap]`, the same bank
index as the sender in a different bank group) confirms it independently of the
BER decoder: **+1.30** slow probes in a window of 1, against the RFM control's
+3.27 and DREAM-C's +1.20. The negative control, the same single row but in a
bank *not* sharing the sender's index (`dream_r_channel[disjoint]`), gives
**-0.02**: the effect is specific to sharing a bank index, not an artifact of a
single-row probe in general.

This is a result of this session's work, not yet covered by the mutation tests
or `attacks/legacy/`.

## Do the tests notice a broken core?

`tools/mutate tests/mutants/dream_r_core.yaml` applies 13 deliberate bugs to
`dream_r_core.h` one at a time (ATM firing at the threshold instead of past it, no
DRFMsb before a second sample, PARA's probability, MINT's window length or
selected activation, a DRFMsb that leaves DARs valid, the group a bank belongs to
and which banks it covers, no explicit sampling, a window round without a held row,
a rate-limit queue that never skips or never ages, a row that is not held in MC-SAR)
and requires `tests/test_dream_r_core.py` to fail on each. The first run killed 12
of 14; the missing test (that the queue forgets old entries) is added, and the
other survivor, clearing the ATM count when a row enters a DAR, changes nothing
because the count is already zero whenever the register is empty, so it is not
listed. The auditor (`tests/mutants/rh_audit.yaml`) kills 5 of 5.

## What is not shown

- **The tolerated-TRH analysis** (Appendix A and B: the revised p and W, ATM's
  bound). The parameters follow Table 4 but their security is not re-derived.
- **The performance results** (Fig. 9, Table 5 slowdowns).
- **Mutation testing of the plugin and the simulator-level replay.** The core is
  mutation-tested (above); the replay is exercised on synthetic good and bad logs
  (`tests/test_dream_r_trace.py`).

## Reproducing

```
uv run pytest tests/test_dream_r_core.py tests/test_dream_r_trace.py   # 22 tests, seconds
uv run pytest tests/test_dream_r.py                                    # 4 simulator runs, ~20 s
```

The traced runs hammer one bank under MINT (the tracked config), MINT with a
short window and a rate-limit queue, PARA, and PARA with ATM-TH 4. The
simulator's output and the guest's share one stream, so a log line is
occasionally cut in half; the replay treats a state its surviving lines cannot
explain as a desync, and the tests compare counts with the plugin's own stats
(`dream_r_num_acts`, `dream_r_num_rounds`, `dream_r_num_drfm`, the per-reason
round counts).
