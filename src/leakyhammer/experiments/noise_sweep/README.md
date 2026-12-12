# noise_sweep

How well can a sender and receiver communicate through a defense, with and
without background memory traffic?

## What it measures

For each defense (and plugin-parameter variant), a sender transmits a message
of one repeated data byte through the defense's latency side effects while a
receiver decodes it. Each configuration is run for several data patterns, once
without noise and once per background-noise rate. From the decoded bits it
reports:

- **bit error rate (BER)**: 0 is a perfect channel, 0.5 is a closed one;
- **raw rate** (Kbps) and **channel capacity** `raw * (1 - H(BER))` (Kbps).

One trial is one gem5 simulation (about 7 minutes and 3 GB of RAM at the
default window; up to 5 hours in the `_scaled` threshold sweeps).

## Run it

```bash
# Collect a sweep (resumes where it left off; -j sets parallel simulations).
python -m leakyhammer.experiments.noise_sweep.run --config default -j 32

# Tables, per-defense CSVs, and capacity-versus-noise figures.
python -m leakyhammer.experiments.noise_sweep.plot --config default

# Just one trial, e.g. RFM with noise:
python -m leakyhammer.experiments.noise_sweep.main --defense rfm \
    --pattern 0x55 --noise-rate 263
```

Both `run` and `plot` require `--config` (a name from `configs/` or a YAML
path) and read the same file, so the figures always describe exactly the
trials that were collected. `run --dry-run` prints one shell command per trial
for your own scheduler.

## Configs

| Config | Trials | What it sweeps |
|---|---|---|
| `default` | 68 | PRAC, RFM, DREAM-C, RRS; 4 data patterns; baseline + noise |
| `quick` | 17 | the same defenses, one data pattern |
| `dream_threshold` | 80 | DREAM-C's threshold `T_TH` in 40/62/125/250/500 |
| `rrs_threshold` | 112 | RRS's swap threshold in 40-800 and 170 (T_RH 1,024 / 6), fixed 20 us window |
| `rrs_threshold_scaled` | 112 | the same thresholds, window 400 ns x T_S (16-320 us) |
| `rrs_low_threshold_scaled` | 112 | `rrs_threshold_scaled` with `srs_low`'s receiver (1.5 us floor instead of 3 us), so single swaps count too |
| `srs_threshold` | 32 | SRS's swap threshold in 40/50, RRS's receiver |
| `srs_low_threshold` | 112 | SRS's swap threshold in 40-800 and 170 with a receiver that accepts a single swap's stall, fixed 20 us window |
| `srs_low_threshold_scaled` | 112 | the same thresholds, window 400 ns x T_S (16-320 us) |
| `srs_low_wide` | 32 | `srs_low` at T_S 50 over eight more data patterns |
| `report` | 68 | The measurements behind the report's Table 1 (see `docs/replication.md`) |

Keys: `variants` (a `defense`, optional plugin `overrides`, optional
`noise_rates`, optional `baseline`/`noise` switches that override the
sweep-wide ones for that variant, and an optional `txn_period_ns` that
overrides the defense's window per bit), `patterns`, `msg_bytes`, `baseline`,
`noise`. The attack programs listen or hammer for the window minus a margin
of 0.5-8 us, so a `txn_period_ns` must be well above that.

With `--table-figure`, `plot.py` also draws the swap-threshold table
(`threshold_table.{pdf,png}`): per T_S, the window, mean swap triggers
(how often the threshold fired; an RRS reswap moves two rows but is one
trigger), baseline BER and capacity, and capacity under noise. Compare each fixed-window sweep with
its `_scaled` twin (`rrs_threshold`, `srs_low_threshold`): with a fixed
window the sender may not reach a high T_S within one window (for RRS it does
not at T_S 100), so a low capacity there can reflect the attacker's budget
rather than the defense.

Since 2026-12-11 RRS and SRS reset their trackers every 32 ms, this device's
tREFW, instead of every 64 ms, and their trackers and tables are half as large
(the RRS paper's sizing rule: tracker entries = the most activations a bank
can see in one epoch, epoch / tRC, divided by T_S, and four table entries per
tracker entry; a shorter epoch allows fewer activations). The sweeps that size the tables per
threshold (the threshold sweeps, `srs_threshold`, `srs_low_wide`) therefore have new
trial names, and results stored before then are not found; rerun them as the
next section describes. `default`, `quick` and `report` take RRS's sizes from
`rrs.yaml`, so their trial names did not change: `run` treats an old trial as
finished and `plot` reads it (a trial's `ramulator.yaml` shows what it ran
with). Their runs end before 32 ms and never fill the tracker, so their numbers
should not move; rerun them with `--force`, or into a new `--batch`, to check.

## Rerunning the RRS and SRS threshold sweeps

The seven sweeps that size RRS's and SRS's tables per threshold
(`rrs_threshold`, `rrs_threshold_scaled`, `rrs_low_threshold_scaled`,
`srs_low_threshold`, `srs_low_threshold_scaled`, `srs_threshold`,
`srs_low_wide`) are 624 trials and about 560 CPU-hours. Most of that is the
three `_scaled` sweeps: a T_S 800 trial with noise takes about 5 hours on its
own, so no number of cores brings the rerun under that. With 64 cores it takes
about 9.5 hours, and from about 120 cores on, about 5.2. Each simulation needs
about 3 GB of RAM.

The commands run on the host, from the repository root, with the simulator
built (see the top-level README). With Docker, write `docker` for `podman`.

1. Start the project container in the background under the name `lh`. Skip
   this if `podman ps` already lists `lh` running `sleep infinity`.

   ```bash
   podman run -d --rm --name lh --security-opt label=disable -v "$PWD":/app/LeakyHammer_UserSys leakyhammer "sleep infinity"
   ```

   Do not start it with `-it` instead: exiting an interactive container stops
   every sweep inside it. The image's entry point is `bash -l -c`, so
   `"sleep infinity"` must stay one quoted word. `--security-opt label=disable`
   is for SELinux hosts.

2. Keep the earlier results by renaming their batch folders, so the new runs
   do not mix with them. The results collected before 2026-12-11 are kept
   as `<config>_64ms`:

   ```bash
   mv results/noise_sweep/rrs_threshold results/noise_sweep/rrs_threshold_64ms
   mv results/noise_sweep/rrs_threshold_scaled results/noise_sweep/rrs_threshold_scaled_64ms
   mv results/noise_sweep/srs_low_threshold results/noise_sweep/srs_low_threshold_64ms
   mv results/noise_sweep/srs_low_threshold_scaled results/noise_sweep/srs_low_threshold_scaled_64ms
   ```

3. Start all seven sweeps at once, one `run.py` each. A sweep finishes only when
   its slowest trial does, so running them one after another adds up their
   5-hour tails. These `-j` values fill 64 cores:

   ```bash
   podman exec -d lh bash -lc 'cd /app/LeakyHammer_UserSys && .venv/bin/python -m leakyhammer.experiments.noise_sweep.run --config rrs_threshold_scaled -j 18 > results/noise_sweep/rrs_threshold_scaled.log 2>&1'
   podman exec -d lh bash -lc 'cd /app/LeakyHammer_UserSys && .venv/bin/python -m leakyhammer.experiments.noise_sweep.run --config rrs_low_threshold_scaled -j 18 > results/noise_sweep/rrs_low_threshold_scaled.log 2>&1'
   podman exec -d lh bash -lc 'cd /app/LeakyHammer_UserSys && .venv/bin/python -m leakyhammer.experiments.noise_sweep.run --config srs_low_threshold_scaled -j 18 > results/noise_sweep/srs_low_threshold_scaled.log 2>&1'
   podman exec -d lh bash -lc 'cd /app/LeakyHammer_UserSys && .venv/bin/python -m leakyhammer.experiments.noise_sweep.run --config rrs_threshold -j 3 > results/noise_sweep/rrs_threshold.log 2>&1'
   podman exec -d lh bash -lc 'cd /app/LeakyHammer_UserSys && .venv/bin/python -m leakyhammer.experiments.noise_sweep.run --config srs_low_threshold -j 3 > results/noise_sweep/srs_low_threshold.log 2>&1'
   podman exec -d lh bash -lc 'cd /app/LeakyHammer_UserSys && .venv/bin/python -m leakyhammer.experiments.noise_sweep.run --config srs_threshold -j 2 > results/noise_sweep/srs_threshold.log 2>&1'
   podman exec -d lh bash -lc 'cd /app/LeakyHammer_UserSys && .venv/bin/python -m leakyhammer.experiments.noise_sweep.run --config srs_low_wide -j 2 > results/noise_sweep/srs_low_wide.log 2>&1'
   ```

   Each line prints an ID and returns at once; the sweeps keep running in the
   container after the terminal closes. On a machine with 250 cores (and 3 GB
   of RAM per simulation), use `-j 72` for the three `_scaled` sweeps, 12 for
   the two fixed-window ones and 4 for the last two. Halve every value to
   leave a shared 64-core machine half free; the rerun then takes about
   18 hours.

4. A minute later, check that the simulations started. This prints how many
   are running, 64 with the values above:

   ```bash
   podman exec lh pgrep -c gem5.opt
   ```

5. Follow the progress. The last line of each log reads
   `[<done>/<total>] <trial>: ok`; a log that has only its first line has not
   finished a trial yet. The `_scaled` sweeps finish last.

   ```bash
   tail -n 1 results/noise_sweep/*.log
   ```

6. When every log has reached its total, list the failures; no output means
   none. To retry, run that sweep's line from step 3 again: it reruns only the
   trials without a successful record.

   ```bash
   grep -h FAILED results/noise_sweep/*.log
   ```

7. Check that SRS's table never filled. Every SRS run should report no eager
   place-backs (see `docs/fidelity/srs.md`), so this prints one line,
   `288 srs_num_eager_placebacks: 0`:

   ```bash
   grep -h srs_num_eager_placebacks results/noise_sweep/srs_*/*/sim.log | sort | uniq -c
   ```

8. Draw the swap-threshold tables. They are written to
   `results/noise_sweep/<config>/analysis/threshold_table.{pdf,png}`:

   ```bash
   podman exec lh bash -lc 'cd /app/LeakyHammer_UserSys && .venv/bin/python -m leakyhammer.experiments.noise_sweep.plot --config rrs_threshold_scaled --no-figures --table-figure'
   podman exec lh bash -lc 'cd /app/LeakyHammer_UserSys && .venv/bin/python -m leakyhammer.experiments.noise_sweep.plot --config rrs_low_threshold_scaled --no-figures --table-figure'
   podman exec lh bash -lc 'cd /app/LeakyHammer_UserSys && .venv/bin/python -m leakyhammer.experiments.noise_sweep.plot --config srs_low_threshold_scaled --no-figures --table-figure'
   ```

## Choosing noise rates

The figure reports capacity at a reference intensity (88% for PRAC, 50% for the
others), where intensity is each rate's position between the smallest and
largest rate in the sweep. The sweep must therefore contain a rate that lands
within 1% of that point, or the figure fails with an `IndexError`. The defaults
(PRAC 275/475/1075/1975, others 200/263/325) were chosen so 475 and 263 hit it;
if you change `noise_rates`, check this first.

## Output

`results/noise_sweep/<batch>/<trial>/` holds the raw log and `result.json`
(parameters, decoded bits, BER, provenance). `plot` writes
`<batch>/analysis/ber_<variant>.csv`, `noise_ber_<variant>.csv` and
`noise_<variant>.pdf`. See `docs/experiments.md` for the record format.
