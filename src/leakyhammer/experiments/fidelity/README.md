# fidelity

Is a defense implemented as specified, and does it bound what it is for?

Two checks, the same for every defense, with one figure each:

1. **Stress hammer** (`hammer.pdf`). The audit harness (`attacks/audit`: one
   process whose threads, one per CPU, each activate N rows of one bank
   round-robin as fast as they can) runs for four refresh windows, with the defense off and on. The plugin
   keeps its own count of the most activations any row received since its last
   mitigation (`prac_peak_count` for PRAC). With the defense on, that peak must
   stay at or under the bound the defense promises; with it off, the same
   hammer must exceed the bound, or the test shows nothing.
   "Off" is the defense's own counters running with a trigger no row reaches
   (`off_threshold`), so the only difference between the two bars is the
   mitigation.
2. **Protocol replay** (`protocol.pdf`). The proof of concept runs with the
   plugin's `debug: true`, and every back-off (for PRAC: alert, the 180 ns
   window, the RFMab recovery, the delay) is replayed from the log against the
   specified values. The figure draws one back-off against the specified
   timeline and tabulates each property with how many back-offs held it.

3. **Timeline** (`prac-timeline.pdf`). One thread hammers five rows two apart, with PRAC's
   `debug: true`; the plugin prints the clock of every activation and every
   mitigation. One subplot per row draws its counter against time (zoomed on the first two back-offs; the run before them is a straight climb), with a red
   line at each alert, a dashed green line at each mitigation that refreshed
   the row (and reset its counter) and a grey band for the time the bank was
   stalled by the recovery. A recovery resets four rows per bank, so the fifth
   row waits for the next back-off.

TPRAC's timeline (`tprac-timeline.pdf`, config `tprac`) has the same five
rows, but no alert is ever raised: a grey band marks each periodic RFM, which
comes every window whatever the counters hold and resets the bank's hottest row,
so the counters climb in a sawtooth far below the back-off threshold.

## Run it

```bash
python -m leakyhammer.experiments.fidelity.run --config prac -j 7
python -m leakyhammer.experiments.fidelity.plot --config prac

# Or one trial (a hammer, or the protocol replay):
python -m leakyhammer.experiments.fidelity.main --config prac --trial hammer_on_rows16
python -m leakyhammer.experiments.fidelity.main --config prac --trial protocol
python -m leakyhammer.experiments.fidelity.main --config prac --trial timeline
```

`run` and `plot` require `--config`. The protocol trial takes about 40 s. A
hammer trial simulates 134 ms of DRAM time per core and takes much longer
(tens of minutes); a config's six hammers run in parallel and need about 3 GB
each.

## Output

`results/fidelity/<batch>/<trial>/` holds `sim.log`, `ramulator.yaml` (the
config with the threshold override) and `result.json`. A hammer's record has
the `peak`; the protocol record has every back-off (in clocks) and the checks.
`plot` refuses a batch with a missing or failed trial, and writes to
`results/fidelity/<batch>/analysis/`: `hammer.pdf`, `hammer.csv`,
`protocol.pdf`, `protocol.csv`, `prac-timeline.pdf`.

## What it does not show

- The peak is of one *aggressor* row's count, not a victim's exposure (the sum
  of its two neighbors'), and not bit flips.
- The protocol replay checks what the plugin logs against the specification
  as the papers quote it, not against the JEDEC document.
- A hammer whose accesses are a flush-and-load round trip apart gets at most
  one activation inside an alert's window, so the bound's slack for the spec's
  three has not been exercised.

## Config

`configs/<defense>.yaml`; every key is required. `defense` and `plugin` name
the defense and its controller plugin; `threshold_param` is the plugin
parameter that triggers a mitigation, tracked at `threshold` and set to
`off_threshold` for the "off" runs; `bound_slack` is what the specification
allows beyond the threshold (the bound is `threshold + bound_slack`);
`peak_counter` is the plugin statistic read for the hammer; `protocol` selects
the replay (`abo`); `rows`, `accesses` and `stride` shape the hammer.

Adding a defense means a config, a plugin statistic for its peak, and a
protocol replay in `main.py`. Everything the figures draw (colors, fonts,
markers) lives in the `STYLE` table in `plot.py`.
