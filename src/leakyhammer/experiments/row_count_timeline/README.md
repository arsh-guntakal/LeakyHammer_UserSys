# row_count_timeline

How many activations does the most-activated row of DRAM have, over time?

A defense's plugin keeps an auditor (`rh_audit.h`) that counts every row's
activations since the row was last mitigated, independently of the defense's own
bookkeeping. With `audit_trace_ns` a DREAM plugin prints the highest of those
counts at a fixed interval (and the highest reached since the previous sample,
so a spike between samples is not lost); with `audit_window_ns` the counts are
forgotten at each refresh window, as the DRAM does.

`plot.py` draws five subplots on one count axis (`dream-r-row-counts.pdf`):

1. a SPEC program (mcf_r, its first 75M instructions: ordinary accesses);
2. to 5. a hammer of 1, 2, 16 and 256 rows of one bank, from one thread, so the
   hammered rows are exactly those listed.

What to look for: an ordinary program never nears the threshold; a hammer's
count rises until the tracker samples the row and a DRFMsb mitigates it, and the
more rows it is spread over the slower any one of them rises (256 rows get under
400 activations each in the run).

A hammer of one row from one thread is weak: the closed-row policy serves about
sixteen accesses per activation. Hammering one row harder needs a second core,
which the guest cannot aim at the same row.

## Run it

```bash
python -m leakyhammer.experiments.row_count_timeline.run --config dream_r
python -m leakyhammer.experiments.row_count_timeline.plot --config dream_r
```

One trial: `main --config dream_r --trial hammer_rows2`. Results go to
`results/row_count_timeline/<batch>/`. The config's `defense` names the defense
whose auditor is read; DREAM-R (`dream_r`) and DREAM-C (`dream_c`, threshold 512, vertical sharing 8) print the series. The config's `overrides` set plugin parameters.
