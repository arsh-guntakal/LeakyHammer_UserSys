# DREAM-R: is it the paper's defense?

DREAM-R did not exist in this repository; this branch implements it and checks
it against the paper. The defense is from *DREAM: Enabling Low-Overhead
Rowhammer Mitigation via Directed Refresh Management* (Taneja and Qureshi,
ISCA 2025), Sec. 4 and Appendix E, read from the PDF. DREAM-C, the paper's
other design, is `docs/fidelity/dream-c.md` (on its own pull request).

DREAM-R has its own LeakyHammer attack programs (`attacks/dream_r/`): LeakyHammer's
RFM receiver is tuned to RFM's stall, and a DRFMsb stalls one bank index in all
8 bank groups, not the channel, so its receiver sits in another bank group (see
"Does DREAM-R leak a covert channel?"). The simulator runs before that section
use the sender as a workload that hammers one bank.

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
| TRH | 2000 for Table 4 | `trh: 2000`; PARA's p and MINT's W derive from it |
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

## Does DREAM-R leak a covert channel? (LeakyHammer)

LeakyHammer turns a RowHammer defense's preventive action into a timing channel
when a sender can trigger the action and a receiver can see its delay. We asked
whether DREAM-R's delayed DRFMsb does this the way PRAC's back-off and RFM's
stall do. In short:

- **At the memory controller**, ATM re-opens the selection-timing leak that MINT
  was designed to avoid.
- **From userspace**, the DRFMsb leaks across bank groups, but weakly: a bit
  error rate of about 0.27 on alternating data and 4.5-5.8 Kbps, against 15.9
  Kbps for RFM in the same simulator.
- **In the sender's own bank**, it looks as if there is no channel, because
  ordinary row-buffer contention drowns the DRFMsb. Measuring there gives the
  wrong answer (see "The same-bank pitfall").

### The memory controller: ATM leaks MINT's selection

Secure MINT mitigates only at the window boundary, so the stall's timing reveals
nothing about which activation was secretly selected (the DREAM paper, Sec. 2.4,
rests MINT's security on the attacker not learning the selection). DREAM-R's ATM
instead forces a DRFMsb mid-window, ATM-TH+1 (=21) activations after the selected
row is sampled, so the stall lands at within-window phase `selected_slot + 21`.
Driving the core directly, the entropy of the forced stall's within-window phase
is 0 bits with ATM off (every stall at the boundary) and 6.54 of a possible 6.63
bits with ATM on: the stall timing leaks almost the whole secret selection. The
parameter-revision alternative (Sec. 4.4: PARA p=1/85, MINT W=97) keeps
mitigation at the boundary and does not leak. Whether this is observable from
userspace was not tested.

### The userspace channel

DREAM-R has its own attack programs (`attacks/dream_r/`). The sender hammers one
bank (bank group 7, bank 3), as RFM's sender does. The receiver probes two rows
of **bank group 0, bank 3**, counts the probes in each 20 us window whose latency
is 250-600 ns, and reads a 1 when the count exceeds 4. It prints its per-window
counts so a threshold can be tuned offline.

The receiver is in another bank group on purpose: a DRFMsb mitigates bank index 3
of every bank group, so the sender's DRFMsbs stall the receiver's bank, while the
sender's row-buffer contention does not reach it. With 100-byte messages and no
added noise (`dream_r_channel`, live receiver):

| Variant                                 | BER, alternating | BER, all four patterns | Capacity (Kbps) |
|-----------------------------------------|------------------|------------------------|-----------------|
| DREAM-R, DRFMsb on                      | 0.272            | 0.324                  | 4.5             |
| DREAM-R, DRFMsb disabled (tracker off) | 0.500            | 0.500                  | 0               |
| no mitigation, plain controller         | 0.500            | 0.500                  | 0               |
| RFM (reference, receiver in the sender's bank) | 0.139     | 0.177                  | 15.9            |

"Alternating" is the 0x55 and 0xAA patterns; a constant pattern can be "decoded"
by always guessing one bit. Capacity is the raw 48.8 Kbps times 1 - H(mean BER
over all four patterns). The two controls fire no DRFMsbs, so the information
comes from the DRFMsb.

The signal is specific to the DRFMsb's bank. A receiver in bank group 0, **bank
2**, which the sender's DRFMsbs do not cover, gets a best-threshold BER of 0.485
with the DRFMsb on (13,720 fired) and 0.497 off. That also rules out an effect
that reaches every bank, such as the controller's priority queue holding up the
whole channel while a DRFMsb waits.

**Under noise.** The noise generator cycles 16 rows of the sender's bank
(`Defense.noise_row_count`; a single row is mostly row-buffer hits under the
closed-row policy and triggered no DRFMsbs, so a first noise sweep measured
nothing). The setting is the time between its accesses, so 100 ns is the
heaviest. With the sender idle, the heaviest noise raises DRFMsb rounds from 791
to 1,389.

| Noise (ns) | none  | 600   | 325   | 200   | 100   |
|------------|-------|-------|-------|-------|-------|
| DRFMsb on, BER alternating | 0.272 | 0.319 | 0.289 | 0.296 | 0.286 |
| DRFMsb on, BER all patterns | 0.324 | 0.321 | 0.309 | 0.300 | 0.302 |
| DRFMsb disabled, BER (all) | 0.500 | 0.500 | 0.500 | 0.500 | 0.500 |

The channel survives, and capacity stays 4.5-5.8 Kbps. Noise moves errors
between patterns instead of adding them: it raises the count in every window
against a fixed threshold, so the idle pattern gets worse (0.19 to 0.29 at the
heaviest noise) while sustained hammering gets better (0.56 to 0.35). The
receiver's built-in threshold is the best possible one at every level. The
lightest noise (600) being slightly worse than the heaviest is unexplained, about
3 standard errors at this message size.

**Why it is weak, and why 0xFF fails.** One DRFMsb stalls a bank for 240 ns, and
the receiver sees only part of what the sender causes: it probes for 12 of every
20 us (the window minus an 8 us margin), so sustained hammering raises its mean
count only from about 4.0 to 4.5 hits per window. The receiver's own probing also
triggers DREAM-R in its bank, about one DRFMsb per window (737 over a run with
the sender idle). Each sender DRFMsb clears every register of its group, the
receiver's included, so when the sender hammers every window the receiver's own
DRFMsbs fall from 737 to 183 and the net gain is about 1.4 stalls per window, not
the 2.2 the sender causes. With the threshold set on alternating data, the
all-hammer level sits on it and 0xFF decodes at chance (0.56). The alternating
patterns are easier partly because an idle window right after a hammer window is
quieter (3.7 hits against 4.0 for a steady idle), probably because the sender's
DRFMsbs have just cleared the receiver's own cycle; this was not traced window by
window.

### The same-bank pitfall

The first measurements put the receiver in the sender's own bank, as RFM's
receiver does, and found no difference between DRFMsb on and off (best-threshold
BER 0.167 on, 0.135 off). There the sender's accesses delay the receiver's probes
directly, a row-buffer contention channel that needs no defense: with the DRFMsb
disabled, the receiver decodes at BER 0.000 in the 440-500 ns band. That signal
is much stronger than the DRFMsb's and hides it, and the narrow 250-350 ns band
used at first missed most of the stall as well. A measurement of any DRFM-style
defense needs the receiver outside the sender's bank.

### Caveats

- One configuration: DDR5-3200, closed-row policy with a cap of 16, one sender
  bank.
- Our DRFMsb is a per-bank command, sent one per bank group back to back (see
  "The model's DRFMsb"), so the eight banks stall within a few clocks rather than
  at one instant. A simultaneous DRFMsb might be more or less observable.
- The noise generator targets the sender's own bank, so its DRFMsbs resemble the
  sender's. Noise from unrelated banks was not tested.
- The bank-2 and same-bank numbers come from the best-threshold decoder, which
  picks its threshold from the same data; the table above is from the live
  receiver. At 1,600 bits per cell the standard error is about 0.011.
- The LeakyHammer paper's PRAC and RFM channels (28.8 and 46.3 Kbps at its lowest
  noise level) were measured on its own setup; the RFM row above is this
  repository's replication of RFM, not the paper's number.

Reproducing: `run.py --config dream_r_channel -j 16` runs the 48-trial sweep and
`plot.py --config dream_r_channel` prints the table and, for receivers that dump
counts, the best-threshold BER per variant. The receiver prints a per-window
`[RECV] Counts:` line; `metrics.parse_counts` and `metrics.optimal_bit_ber` read
it.

## What is not shown

- **The tolerated-TRH analysis** (Appendix A and B: the revised p and W, ATM's
  bound). The parameters follow Table 4 but their security is not re-derived.
- **The performance results** (Fig. 9, Table 5 slowdowns).
- **A better receiver, or other noise.** The receiver counts hits in one band
  against a fixed threshold. Correlating spike times with the sender's clock,
  longer windows, or repeating each bit were not tried, and noise from banks
  other than the sender's is untested.
- **Whether the ATM selection leak is observable from userspace.** It is shown at
  the controller only; the cross-bank receiver makes it testable.
- **A fix** for the channel.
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
