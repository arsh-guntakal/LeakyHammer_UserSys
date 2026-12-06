# fingerprint: a website-fingerprinting side channel on RRS

The covert-channel experiments (`noise_sweep`, `poc`) show two cooperating
processes can send bits over RRS's swap stalls. This experiment shows the
weaker but more realistic side channel from the LeakyHammer paper: a victim
that is *not* cooperating still leaks *which* of several activation patterns
it is running, because each pattern produces a distinct sequence of swaps that
an unprivileged spy can time.

It is a toy. The paper fingerprints real browser traces of 40 websites; here a
"website" is a short, fixed per-window intensity profile the victim replays.
The mechanism under test — the spy recovering a swap-count trace and a
classifier mapping it to the profile — is the real one.

## How it works

- **Victim** (`attacks/rrs/victim.cc`): each window, drives its own row pair
  at the profile's intensity for that window: `0` idle, `1` hammer until the
  first swap then stop, `2` hammer the whole window (repeated re-swaps). The
  profile string is the website's signature.
- **Spy** (`attacks/rrs/spy.cc`): the paper's fingerprinting routine in
  miniature. Each window it probes one row of its own and counts swap-length
  stalls. A swap is an all-rank controller stall, so the spy sees the victim's
  swaps without sharing its rows. It counts with a lower floor
  (`RRS_FP_SWAP_FLOOR_NS`) than the covert receiver, so single swaps register.
- **Classifier** (`plot.py`): nearest neighbour, leave-one-out, L1 distance
  over the per-window counts. Reports accuracy and a confusion matrix.

Each noise rate in the config is one "visit", so a profile is recorded several
times and the classifier has something to hold out. The simulator is
deterministic, so visits differ only through the background-noise process:
with `noise_rates: [0]` every trace of a profile is identical and the task is
trivial; the noisy visits are what make classification non-trivial (compare
the paper's clean vs. SPEC-noise accuracy).

## Running it

```sh
# Build the two guest programs (once, after gem5 is built):
tools/compile-attacks fingerprint

# Run every visit the config describes (fast: traces are 12 windows):
python -m leakyhammer.experiments.fingerprint.run --config default -j 8

# One visit, from the command line:
python -m leakyhammer.experiments.fingerprint.main \
    --defense rrs --name news --levels 012012012012

# Classify the batch, print accuracy + validity, write the confusion matrix:
python -m leakyhammer.experiments.fingerprint.plot --config default
```

## What it provides

- One `result.json` per visit under `results/fingerprint/<batch>/<profile>_r<rate>/`,
  holding the spy's `trace` (per-window swap counts) and the parameters.
- `results/fingerprint/<batch>/figure.pdf`: the confusion matrix.
- Printed: classifier accuracy vs. chance, and the attack-validity check.

## Validity

Per `docs/attack-validity.md`, a channel result is only believed after a
check. `plot.py`'s `validity()` runs it on every batch:

- **aligned**: every trace is `trace_len` windows long.
- **self_trigger_quiet**: on the clean (no-noise) `idle` visit the spy's own
  self-trigger rate is small (< 0.5 swaps/window). The spy re-activates its
  probe row across refreshes, so this floor is not zero, but it is a small,
  victim-independent offset — far below the signal — so it does not leak.
- **victim_triggers**: the `busy` profile produces clearly more spy swaps than
  `idle`, so the defense fires and the spy sees it.
- **beats_chance**: the classifier does better than guessing.

The checks measure the `idle` and `busy` controls on their **noiseless**
visits, so the noise generator's own swaps are not charged to the spy.

Keep an `idle` (all `0`) and a `busy` (all `2`) profile in any config so the
controls are present.
