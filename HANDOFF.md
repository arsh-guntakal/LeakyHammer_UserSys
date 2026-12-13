# Handoff: DREAM-C spread-probe receiver and the T_TH sweep

*Written for Justin and his coding agent. The goal of this branch is to re-run
one DREAM-C sweep with a corrected receiver and report the numbers back.*

## TL;DR

The DREAM-C covert-channel receiver was triggering the defense with its own
probing at low thresholds, which bent the bit-error-rate (BER) curve. This
branch adds a corrected receiver (`dream_k8_spread`) and a config to sweep it.
**Task: build this branch, run `dream_c_spread_tth.yaml`, and report the BER
and idle spike counts per threshold.** No code changes are needed.

## Background (the problem)

LeakyHammer covert channel against DREAM-C: a sender hammers a gang of rows to
drive its shared counter to the threshold `T_TH`, which makes the controller
issue a round of DRFMab commands (all 32 banks of the rank stall ~3.3 us at
k=8). A receiver in a different bank times its own accesses and counts those
stalls per window to decode a bit (sender hammering = 1, idle = 0).

Sweeping `T_TH` with the old receiver (`dream_k8_w100_longstall`, 2048 probe
rows) gave a **U-shaped** BER curve: BER fell from T_TH 128 to 512, then rose
again. The right arm (T_TH >= 512, BER rising with T_TH) is expected: a higher
threshold means the sender triggers fewer rounds per window. The left arm
(T_TH <= 256) is an artifact: **the receiver's own probing pushed gang counters
past the low threshold, so it triggered DRFMab rounds itself even when the
sender was idle.** Those self-caused rounds were miscounted as 1s, so the
all-zero runs had a high error rate. This is the same effect the report notes
for PRAC ("the receiver's own probe loop hammers its row past the threshold").

Measured with the old receiver, no noise (alt BER = mean of 0x55 and 0xAA;
"idle spikes" = mean rounds the receiver counted per window with the sender
idle):

| T_TH | BER  | idle spikes/window |
|------|------|--------------------|
| 128  | 0.214| 3.38  (self-triggering) |
| 256  | 0.124| 1.59  (self-triggering) |
| 512  | 0.063| 0.00  (clean)           |
| 1024 | 0.232| 0.00                    |
| 2048 | 0.371| 0.00                    |

The non-zero idle spikes at T_TH 128/256 are the bug.

## The fix (`dream_k8_spread`)

A gang counter is `(row XOR mask) mod DCT_ENTRIES` (DCT_ENTRIES = 8192). The old
receiver probed 2048 rows at stride 4, which the XOR grouping maps onto only
2048 distinct counters, so continuous probing piled activations onto those few.

`dream_k8_spread` probes **stride 1 over 8192 rows -- one row per gang
counter** -- so its activations spread evenly over all 8192 counters and its
per-counter load drops ~4x, staying far under even T_TH 128. Detection is
unaffected: a DRFMab stalls all 32 banks, so the receiver sees every real round
regardless of which rows it probes. It still skips the sender's own counter.

Everything else matches `dream_k8_w100_longstall` (100 us window, counts
accesses slower than 2 us, 5 us end-of-window margins). The only source change
is making the probe stride a build knob (`DREAM_PROBE_ROW_STRIDE`, overridable,
defined at the end of `attacks/dream/dream_attack.hh`); the existing dream
binaries are byte-identical, so no prior result is affected. Lint is clean and
the 220-test unit suite passes.

## How to build

Standard project build inside the project container / uv environment (see
`README.md` and `CLAUDE.md`). From a checkout of this branch:

```
tools/build              # ramulator2 + gem5 + attacks (first time)
# or, if the simulator is already built:
tools/build --attacks
```

Do **not** modify the attack sources, compiler, or build flags: DREAM results
depend on the guest binary layout (compiler g++ 9.4, source-path mapping, and
stack strings -- see CLAUDE.md "Experiments and results"). Just build and run.

## How to run

```
.venv/bin/python -m leakyhammer.experiments.noise_sweep.run \
    --config src/leakyhammer/experiments/noise_sweep/configs/dream_c_spread_tth.yaml \
    --batch dream_c_spread_tth -j <jobs>
```

96 simulations (6 thresholds x 4 patterns x [1 baseline + 3 noise rates]). Each
peaks near 3 GB of RAM and takes roughly an hour; set `-j` to what the machine's
free memory allows. Results land in
`results/noise_sweep/dream_c_spread_tth/<trial>/result.json` (+ `sim.log`).

## How to check validity (do this before trusting the numbers)

For every run: `result.json` has `status: "ok"`, `resyncs: 0`, and
`min_sleep_assert > 0`. A run with resyncs lost sync and must not be averaged.

The fix is working if the **idle runs** (`p0x00`) now report ~0 spikes at every
threshold, including 128 and 256. Each `sim.log` has a line:
`[DREAM-RECV] Spike histogram (count: nWindows): 0:<n> 1:<n> ...`
For an idle run this should be almost entirely `0:<almost all windows>`.
(See `docs/attack-validity.md`.)

## Expected result

With the receiver no longer self-triggering, idle windows go clean at every
T_TH, so the left arm should lift and the curve should become monotonic: low
BER at low T_TH (the sender triggers many rounds per window), rising with T_TH.
Compare against the old U-shaped numbers in the table above. The T_TH 512 point
should stay about the same (it was already clean, BER ~0.06).

## What to report back

Per (T_TH, noise rate): the alt BER (mean of 0x55, 0xAA), the all-four-pattern
mean BER, channel capacity, the idle (0x00) mean spikes/window, and resyncs.
A table like the one above, plus the same for the three noise rates, is enough
to redraw the figure and confirm the curve straightened.
