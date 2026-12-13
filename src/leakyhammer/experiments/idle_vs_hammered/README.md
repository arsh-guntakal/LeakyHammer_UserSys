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

## DREAM-R and DREAM-C, at T_RH 1024

`dream_r.yaml` and `dream_c.yaml` are dedicated, paper-sized figures
(`dream-r-idle-vs-hammered.pdf`, `dream-c-idle-vs-hammered.pdf`), both at the
appendix's RowHammer threshold of 1,024 (DREAM-R's own `trh: 1024`; DREAM-C at
T_TH 512, vertical sharing 8, the paper's pairing for that threshold).
`all_defenses.yaml` draws the same two defenses again alongside the other
four, at the same settings, in one taller investigation figure.

- **DREAM-C** probes 128 rows, like every other defense: its DRFMab stalls the
  whole rank, so the probe sees it (idle: 0 mitigations, longest access 431
  ns; hammered: 10 mitigations, longest access 3,729 ns) regardless of where
  it sits.
- **DREAM-R** probes a single, repeated row instead. With 128 rows (what every
  other defense here uses) the probe's own traffic alone drives its own
  bank's MINT window on nearly every window, idle or not, so no hammering
  case would show a difference; see "A covert channel" in
  `docs/fidelity/dream-r.md`. With one row, idle (134 slow accesses) and
  hammered-disjoint (135) are close but not equal, and hammered-overlap (174)
  is clearly not close to either. The lone extra slow access in disjoint is
  real, not simulation noise: a control that hammers an unrelated bank with
  the mitigation's threshold set unreachably high (so no extra commands are
  issued at all) gives the exact same count idle or hammered. So disjoint's
  hammer, even though its DRFMsb never targets the probe's bank, is still
  issuing hundreds of extra commands that queue on the shared command bus and
  very occasionally delay the probe — a real but roughly 40x weaker effect
  than overlap's, through ordinary bus contention rather than the group-wide
  stall. Overlap is the channel worth calling DREAM-R's covert channel; this
  residual is the kind of signal any extra traffic leaves on a shared bus.

## DREAM-R's two hammered cases

A DRFMsb stalls the banks of one bank index, one in each bank group, so a probe
only feels the hammer's DRFMsbs when it shares the hammer's bank index. The
`all_defenses` config therefore probes DREAM-R three times: idle, hammered with
a probe in another bank index ("disjoint", bank 0 against the hammer's bank 3)
and hammered with the probe in the hammer's index ("overlap", `probe_bank` 3).
An attacker does not choose this: it depends on how the physical addresses it
is given map to banks. The other defenses stall a whole rank or channel, so
they have one hammered case.
