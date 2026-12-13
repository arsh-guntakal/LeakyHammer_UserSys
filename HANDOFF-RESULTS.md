# Handoff: RRS noise sweeps on the updated parameters

## What was run

Three RRS noise sweeps, on the tip of `fidelity/rrs` at commit `7e6f92b`
("RRS: sweep the thresholds with a receiver that also counts single swaps").
That commit carries the updated parameters: a 32 ms RRS epoch (this device's
tREFW), tracker and table sizes halved to the paper's rule for that epoch, and
T_S 170 (T_RH 1,024 / 6) added to the sweep.

| Config | Trials | Window | Receiver floor |
|---|---|---|---|
| `rrs_threshold` | 112 | fixed 20 us | 3 us (RRS's own) |
| `rrs_threshold_scaled` | 112 | 400 ns x T_S (16-320 us) | 3 us |
| `rrs_low_threshold_scaled` | 112 | 400 ns x T_S (16-320 us) | 1.5 us (also counts single swaps) |

Each sweep covers T_S 40, 50, 100, 170, 200, 400 and 800, four data patterns
(0x00, 0x55, 0xAA, 0xFF) of 100 bytes, and one baseline plus three noise rates
(200, 263, 325 ns) per pattern. All 336 trials finished with `status: "ok"`.

Not run: the SRS sweeps, `default`, `quick`, `report` and `dream_threshold`.
The validity check in `docs/attack-validity.md` and the pytest tiers were not
run either.

## How it was run

- Worktree detached at `origin/fidelity/rrs`. The local `fidelity/rrs` was
  stale (ac7aab8, without the updated parameters).
- The simulator and the guest attack programs were built in the worktree with
  `tools/build --all` (the main checkout's build predated these plugin
  changes).
- `.venv/bin/python -m leakyhammer.experiments.noise_sweep.run --config <name> -j 112`
  for each sweep. The first ran alone; the two scaled sweeps ran together.
- `.venv/bin/python -m leakyhammer.experiments.noise_sweep.plot --config <name> --table-figure`
  for the tables, CSVs and figures.

## Results

Capacity in Kbps. "Noise" is the mean over the three noise rates and four
patterns. `low` is `rrs_low_threshold_scaled`.

| T_S | Window | Baseline BER | Baseline cap | Noise cap | Noise cap (low) |
|---|---|---|---|---|---|
| 40 | 16 us | 0.106 | 29.99 | 9.65 | 8.15 |
| 50 | 20 us | 0.113 | 23.59 | 6.92 | 2.62 |
| 100 | 40 us | 0.141 | 10.10 | 9.28 | 9.29 |
| 170 | 68 us | 0.153 | 5.50 | 5.46 | 5.32 |
| 200 | 80 us | 0.155 | 4.60 | 4.54 | 4.52 |
| 400 | 160 us | 0.164 | 2.17 | 2.18 | 2.21 |
| 800 | 320 us | 0.168 | 1.05 | 1.03 | 1.04 |

(Baseline BER and capacity are from `rrs_threshold_scaled`.)

`rrs_threshold` (fixed 20 us window) for comparison:

| T_S | Baseline BER | Baseline cap | Noise BER | Noise cap |
|---|---|---|---|---|
| 40 | 0.266 | 8.04 | 0.380 | 2.03 |
| 50 | 0.113 | 23.59 | 0.281 | 6.92 |
| 100 | 0.499 | 0.00 | 0.476 | 0.08 |
| 170 | 0.453 | 0.31 | 0.453 | 0.31 |
| 200 | 0.488 | 0.02 | 0.483 | 0.04 |
| 400 | 0.500 | 0.00 | 0.497 | 0.00 |
| 800 | 0.499 | 0.00 | 0.499 | 0.00 |

Reading it:

- With a fixed 20 us window the sender cannot reach T_S >= 100 within one
  window, so its 1-bits read as 0s and BER sits near 0.5. That is the
  attacker's budget, not RRS closing the channel; the scaled sweeps confirm it
  (the channel stays open at every threshold once the window grows with T_S).
- Noise matters only at T_S 40 and 50, where the window is short. From T_S 100
  up, noise changes capacity by a few percent at most.
- The 1.5 us receiver floor makes almost no difference except at T_S 50 under
  noise (2.62 against 6.92 Kbps).

## Where things are

In this commit, per sweep, under `results/noise_sweep/<config>/`:

- `analysis/`: the summary CSVs (`ber_*.csv`, `noise_ber_*.csv`), per-variant
  noise figures (`noise_*.pdf`), and the swap-threshold table
  (`threshold_table.png` and `.pdf`).
- `<trial>/result.json`: one provenance record per trial (parameters, status,
  git revision, hashes of the Ramulator config and guest programs).

`results/` is gitignored, so these were added with `git add -f`.

Not in git (local only, about 266 MB): the raw gem5 output of every trial
(`stats.txt`, `sim.log`, `config.ini`, `ramulator.yaml` and so on). They are in
the worktree that ran the sweeps,
`/app/LeakyHammer_UserSys/.claude/worktrees/rrs-noise-sweep/results/noise_sweep/`.
Regenerate them with the `run` command above.

## Caveats

- The simulation is deterministic but depends on the guest's memory layout
  (see CLAUDE.md), so reruns need the same compiler (`g++` 9.4) and the same
  `build.py` source path mapping to reproduce these numbers.
- The `rrs_threshold` results from before the 32 ms epoch change are not
  comparable and were not re-measured side by side here.
