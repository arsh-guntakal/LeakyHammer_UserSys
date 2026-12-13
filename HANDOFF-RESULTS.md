# Results: DREAM-C spread-probe receiver, T_TH sweep

Reply to `HANDOFF.md`. The sweep was run as specified, with no code changes.

## What was run

- Branch `covert_channel/dream-c-spread` at `479b0e2`, in a fresh worktree.
- `tools/build` (Ramulator2, gem5, attack programs), then:

```
.venv/bin/python -m leakyhammer.experiments.noise_sweep.run \
    --config src/leakyhammer/experiments/noise_sweep/configs/dream_c_spread_tth.yaml \
    --batch dream_c_spread_tth -j 48
```

- 96 trials (6 thresholds x 4 patterns x 4 noise rates), about 2h40m wall time.
  All 96 have `status: "ok"`.
- T_TH 1000000000 is the sixth threshold; it behaves as a defense-never-fires
  control (BER 0.5 everywhere).
- The unit tests and the integration and experiment tiers were not run.

## Where the results are

`results/noise_sweep/dream_c_spread_tth/<trial>/` holds `result.json`,
`sim.log` and `ramulator.yaml` for each trial. `results/` is gitignored, so
these files were added with `git add -f`. The gem5 `m5out/` directories were
left out (about 1 MB each); they are not needed to redo the analysis.

## Validity filter

A trial counts only if `status == "ok"`, `resyncs == 0` and
`min_sleep_assert > 0`. 11 of 96 fail it and are excluded from the means below:

- T_TH 128: noise 0 AA, FF; noise 200 all four patterns; noise 263 and 325 0x55.
- T_TH 256: noise 0 FF; noise 325 0x00.
- T_TH 512: noise 200 AA.

## Table

Alt BER is the mean of 0x55 and 0xAA; mean BER is over all four patterns; `n`
is the number of valid trials averaged. Idle spikes are the mean spikes per
window in the `p0x00` run, from the `[DREAM-RECV] Spike histogram` line.

| T_TH | Noise | Alt BER (n) | Mean BER (n) | Idle spikes | Invalid patterns |
|---|---|---|---|---|---|
| 128 | 0 | 0.161 (1) | 0.238 (2) | 3.38 | AA, FF |
| 128 | 200 | none valid | none valid | 5.67 | all |
| 128 | 263 | 0.165 (1) | 0.162 (3) | 5.17 | 55 |
| 128 | 325 | 0.159 (1) | 0.157 (3) | 4.96 | 55 |
| 256 | 0 | 0.076 (2) | 0.105 (3) | 1.67 | FF |
| 256 | 200 | 0.123 (2) | 0.121 (4) | 3.03 | none |
| 256 | 263 | 0.182 (2) | 0.186 (4) | 2.72 | none |
| 256 | 325 | 0.089 (2) | 0.060 (3) | 2.59 | 00 |
| 512 | 0 | 0.071 (2) | 0.066 (4) | 0.00 | none |
| 512 | 200 | 0.134 (1) | 0.131 (3) | 0.81 | AA |
| 512 | 263 | 0.176 (2) | 0.167 (4) | 0.64 | none |
| 512 | 325 | 0.211 (2) | 0.209 (4) | 0.54 | none |
| 1024 | 0 | 0.231 (2) | 0.228 (4) | 0.00 | none |
| 1024 | 200 | 0.341 (2) | 0.338 (4) | 0.41 | none |
| 1024 | 263 | 0.324 (2) | 0.317 (4) | 0.32 | none |
| 1024 | 325 | 0.312 (2) | 0.305 (4) | 0.27 | none |
| 2048 | 0 | 0.370 (2) | 0.365 (4) | 0.00 | none |
| 2048 | 200 | 0.397 (2) | 0.389 (4) | 0.20 | none |
| 2048 | 263 | 0.393 (2) | 0.387 (4) | 0.16 | none |
| 2048 | 325 | 0.387 (2) | 0.384 (4) | 0.13 | none |
| 10^9 | all | 0.500 | 0.500 | 0.00 | none |

## Findings

- **The fix did not work at T_TH 128 and 256.** The handoff expected idle runs
  near 0 spikes everywhere. Idle spikes are 3.38 (T_TH 128) and 1.67 (T_TH 256)
  without noise, against 3.38 and 1.59 for the old receiver. T_TH 512 and up
  are clean.
- **The no-noise curve is still U-shaped.** Alt BER is 0.161 (one valid
  pattern), 0.076, 0.071, 0.231 and 0.370 for T_TH 128 to 2048; the old
  receiver gave 0.214, 0.124, 0.063, 0.232 and 0.371. The T_TH 128 point rests
  on one pattern.
- **T_TH 128 is unreliable:** 7 of its 16 trials lost sync, and no noise-200
  pattern is valid. The idle histograms at 128 and 256 are bursty (most
  windows 0, a minority 3 to 27 spikes), which does not look like even
  self-triggering from probing. The unchanged 3.38 at T_TH 128 suggests a
  spike source other than the probe stride. This was not investigated.
- **Channel capacity was not computed.** `result.json` has no capacity field;
  it can be derived from BER and the window time.
