# idle_vs_hammered

Does a defense's mitigation reveal that something is being hammered?

A probe thread (`attacks/audit/probe.cc`) times 6,000 back-to-back flushed
loads, cycling through 128 rows of one bank so that none of them nears a
back-off threshold on its own activations. A second thread hammers two rows of
a different bank until the probe finishes, or, in the idle run, starts and does
nothing, so both runs have the same threads and memory layout. Each defense is
probed both ways.

`plot.py` draws one subplot per (defense, case) on the same axes
(`prac-tprac-idle-vs-hammered.pdf`) and writes `summary.csv`: each trace's median latency,
its accesses above 300 ns, its longest access, and the plugin counters (alerts,
periodic RFMs).

What to look for:

- **PRAC** raises an Alert Back-Off only when the hammer drives a row to the
  threshold: the hammered trace has a few stalls of 1.5 us and more that the
  idle one lacks (`alerts` 3 against 0).
- **TPRAC** stalls the rank every window whatever the hammer does: both traces
  hold the same periodic stalls (the same number of slow accesses, the same
  number of RFMs, no alerts), so a receiver sees nothing that depends on the
  hammering through the mitigation.
- The 1 us comb in every trace is all-bank refresh, once per tREFI.

The two TPRAC traces are not identical access for access: the hammer adds a
little contention, which shifts where the stalls fall in the sequence by an
access or two. That is the ordinary memory contention any shared bus has, not
the defense.

## Run it

```bash
python -m leakyhammer.experiments.idle_vs_hammered.run --config default -j 4
python -m leakyhammer.experiments.idle_vs_hammered.plot --config default
```

One trial: `main --config default --defense tprac --case hammered`. Results go
to `results/idle_vs_hammered/<batch>/`.

## DREAM-R's two hammered cases

A DRFMsb stalls the banks of one bank index, one in each bank group, so a probe
only feels the hammer's DRFMsbs when it shares the hammer's bank index. The
`all_defenses` config therefore probes DREAM-R three times: idle, hammered with
a probe in another bank index ("disjoint", bank 0 against the hammer's bank 3)
and hammered with the probe in the hammer's index ("overlap", `probe_bank` 3).
An attacker does not choose this: it depends on how the physical addresses it
is given map to banks. The other defenses stall a whole rank or channel, so
they have one hammered case.
