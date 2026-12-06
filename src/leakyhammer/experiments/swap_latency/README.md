# swap_latency: what an RRS swap looks like to a spy

Records the latency of every probe the fingerprinting spy makes, over time,
while the fingerprinting victim replays a known per-window pattern. The
default config sends the bits of `'M'` (`01001101`), one swap per 1-bit. The
figure shades each 20 µs window and labels it with what the victim sent and
how many swaps the spy counted, so it shows information crossing the channel:
refreshes give short bumps in every window, and a ~2 µs swap stall appears in
the windows where the victim was active. In the side channel the pattern is
the victim's secret activity; in the covert channel it is the message.

It reuses the `fingerprint` experiment's victim and spy (`attacks/rrs/`); the
spy's third argument `1` makes it buffer every probe and print them after the
run (`[SPY] lat <start_ns> <latency_ns>`), along with each window's start
(`[SPY] window <i> <start_ns>`). The first window is followed by a one-window
pause (both programs inherit this from the covert sender and receiver), so
there is an unshaded gap after it.

## Running it

```sh
# Build the victim and spy (once, after gem5 is built):
tools/compile-attacks fingerprint

# Record each profile in the config (one short run for "default"):
python -m leakyhammer.experiments.swap_latency.run --config default

# The mechanism alone, a hammering victim against an idle one:
python -m leakyhammer.experiments.swap_latency.run --config busy_idle

# One profile, from the command line:
python -m leakyhammer.experiments.swap_latency.main --name M --levels 01001101

# Draw the figure and print each panel's numbers:
python -m leakyhammer.experiments.swap_latency.plot --config default
```

## What it provides

- One `result.json` per profile under `results/swap_latency/<batch>/<profile>/`,
  holding every probe as `[start_ns, latency_ns]` (`samples`).
- `results/swap_latency/<batch>/figure.{pdf,png}`: one panel per profile, each
  window shaded (red tint active, gray idle) and labelled "sent"/"saw", with
  the spy's 1500 ns threshold drawn and a dot on every swap stall. A "saw"
  count that disagrees with what was sent is drawn in red.
- Printed per profile: the sent levels, the spy's counts, the misread
  windows, probe statistics (stalls, median and largest stall, largest
  non-stall latency), and every swap the RRS plugin logged, with its
  approximate time and whether the victim's or the spy's row triggered it.
  The configs turn on the plugin's `debug` output for this; it only prints
  and does not change simulated timing.

The spy's own probing self-triggers an occasional swap (see the fingerprint
experiment's validity check), so an idle window can now and then show one;
it appears as a red "saw" label.
