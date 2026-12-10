# spec_slowdown

What does each RowHammer defense cost an ordinary program?

## What it measures

Benchmarks from SPEC CPU2017 run on one simulated core under the baseline (no
defense) and every defense (PRAC, RFM, DREAM-C, RRS), each stopped after the
same number of committed instructions. A bar is the simulated time (gem5's
`simSeconds`) to commit them, divided by the baseline's time on the same
benchmark. The chart has one group of bars per benchmark and a geometric mean.

SPEC CPU2017 is proprietary and **never committed**. `tools/stage-spec` builds
the benchmarks with the install's own tools and copies the programs and inputs
to `build/spec-binaries/` (gitignored); nothing of SPEC enters the repository.

## Run it

```bash
export LEAKYHAMMER_SPEC_DIR=/path/to/cpu2017      # a licensed install
tools/stage-spec 505.mcf_r 519.lbm_r 541.leela_r 531.deepsjeng_r 544.nab_r 557.xz_r
python -m leakyhammer.experiments.spec_slowdown.run --config default -j 30
python -m leakyhammer.experiments.spec_slowdown.plot --config default

# Or one trial:
python -m leakyhammer.experiments.spec_slowdown.main --benchmark mcf_r \
    --args "inp.in 0" --defense dream --max-insts 1000000
```

`run` and `plot` require `--config`. The `default` config is 6 benchmarks x 5
configurations = 30 runs, about 9 minutes in parallel (each run peaks near
3 GB). Simulation speed varies ~9x between benchmarks (`lbm_r` is the slowest,
about 19K simulated instructions per host second), so the instruction cap is
sized for it.

## The paper figures

Two configs draw the paper's figures. Both divide each technique by its own
no-defense memory system (`matched_controls`): DREAM-C by `baseline_allbank`
(its all-bank refresh, controller included) and PRAC and TPRAC by `baseline`.
The controllers, refresh schemes and (for PRAC) DRAM timings differ, so a bar is
the mitigation's own cost.

- `configs/spec.yaml` draws `spec.pdf`: a double-column-width (7.16 in) overview
  with one group of bars per SPECrate 2017 program (all 23) and a geometric
  mean. Measured: baseline, DREAM-C, PRAC, TPRAC at their default parameters.
  DREAM-R and RRS, and any program not staged, are hatched placeholders at 1.0x
  that say nothing about their value. The value axis is truncated at 0.9x.
- `configs/vary-threshold.yaml` draws `vary-threshold.pdf`: a single-column
  figure of geometric-mean slowdown against the RowHammer threshold T_RH (128 to
  4096), one line per technique, with a dashed line at 1.0 for the baseline. The
  tracker threshold (DREAM-C's T_TH, PRAC's back-off) is T_RH / 2; TPRAC adds
  one RFM per (T_RH / 2) x 48 ns, the time to activate one row that often. PRAC's
  and TPRAC's DRAM timing changes make them slower than the baseline even at
  a very high threshold.

```bash
python -m leakyhammer.experiments.spec_slowdown.run --config spec -j 100
python -m leakyhammer.experiments.spec_slowdown.plot --config spec
python -m leakyhammer.experiments.spec_slowdown.run --config vary-threshold -j 150
python -m leakyhammer.experiments.spec_slowdown.plot --config vary-threshold
```

## Output

`results/spec_slowdown/<batch>/<benchmark>_<config>/` holds `sim.log`, gem5's
`m5out/` and `result.json`. `plot` prints the table and writes `<config>.pdf`, `<config>.png` and `<config>.csv` in the
batch directory.

## Read the numbers with these limits in mind

- **A prefix, not a SPEC score.** Each run covers only the first N million
  instructions of the *test* input (mostly start-up work), not a full or
  reference run. It says how the defenses cost an early slice of each program.
- **Baseline differs by more than the defense.** The baseline config
  (`nomitig.yaml`) uses a different controller implementation than the
  defenses and, for DREAM-C and RRS, a different refresh scheme (all-bank
  instead of delayed refresh). Part of any gap is that, not the mitigation.
- **One deterministic run per cell**, so no error bars; differences of a few
  tenths of a percent should not be read as ordering.
- **Do not put results under `/tmp`**: gem5 redirects guest paths there, so the
  program cannot find its inputs and stops early (recorded as failed).
- A run that stops before the instruction cap (the program failed) is stored
  as failed and its benchmark is left out of the chart, never averaged in.
