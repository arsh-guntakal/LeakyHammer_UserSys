"""One swap-latency trial: the latency of every spy probe over time.

The fingerprinting victim replays a known per-window pattern (for example the
bits of a character, one swap per 1-bit) while the spy records the start time
and latency of every probe, the start of every window, and its per-window swap
count. A figure can then show what the spy sees window by window: refresh
bumps on a fixed schedule, and a ~2 us swap stall in each window the victim
was active. Also defines the config "run.py" and "plot.py" share.

Example, one trial from the command line:

    python -m leakyhammer.experiments.swap_latency.main \
        --name M --levels 01001101
"""

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from leakyhammer import results, sim
from leakyhammer.config import load_yaml_config
from leakyhammer.defenses import Variant, get_defense, parse_variant

EXPERIMENT = "swap_latency"
"""Directory name under the results root."""

CONFIG_DIR = Path(__file__).parent / "configs"
"""Where named configs live."""

SWAP_FLOOR_NS = 1500
"""Latency above which a probe counts as a swap stall; keep in sync with
RRS_FP_SWAP_FLOOR_NS in "attacks/rrs/fingerprint.hh"."""

_CONFIG_KEYS = {"variant", "trace_len", "profiles"}

_SAMPLE_LINE = re.compile(r"^\[SPY\] lat (\d+) (\d+)$", re.MULTILINE)
"""The spy's line for one probe: start time and latency, in ns."""

_WINDOW_LINE = re.compile(r"^\[SPY\] window (\d+) (\d+)$", re.MULTILINE)
"""The spy's line for one window: its index and start time, in ns."""

_TRACE_LINE = re.compile(r"\[SPY\] trace:([0-9 ]*)")
"""The spy's per-window swap counts."""

_FIRST_WINDOW_LINE = re.compile(r"\[SPY\] End of first window: (\d+)")
"""The absolute end of the spy's first window, in ns."""

_SWAP_LINE = re.compile(
    r"^\[Ramulator::RRS\] SWAP bank=(\d+) src=(\d+) dst=(\d+) clk=(\d+)$",
    re.MULTILINE,
)
"""The RRS plugin's own line for one swap (printed when its debug is on)."""


@dataclass(frozen=True)
class LatencyConfig:
    """Which victim profiles to record, one panel each.

    - name (str): batch name (the config file's stem).
    - variant (Variant): the defense (and any plugin overrides) under test.
    - trace_len (int): windows recorded; every profile is this long.
    - profiles (tuple[tuple[str, str], ...]): ordered (name, levels) pairs;
      "levels" is a digit-per-window intensity string (0, 1 or 2).
    """

    name: str
    variant: Variant
    trace_len: int
    profiles: Tuple[Tuple[str, str], ...]


def load_config(config: Union[str, Path]) -> LatencyConfig:
    """Loads a swap-latency config by name or by file path."""
    name, raw = load_yaml_config(config, CONFIG_DIR, _CONFIG_KEYS)
    if not raw.get("profiles"):
        raise ValueError(f"{name}: 'profiles' must list at least one entry")
    trace_len = int(raw.get("trace_len", 0))
    profiles: List[Tuple[str, str]] = []
    for pname, levels in dict(raw["profiles"]).items():
        levels = str(levels)
        if not trace_len:
            trace_len = len(levels)
        if len(levels) != trace_len or any(c not in "012" for c in levels):
            raise ValueError(
                f"{name}: profile '{pname}' must be {trace_len} digits of "
                f"0-2, got '{levels}'"
            )
        profiles.append((str(pname), levels))
    variant = parse_variant(raw.get("variant") or {"defense": "rrs"})
    return LatencyConfig(name, variant, trace_len, tuple(profiles))


@dataclass(frozen=True)
class Trial:
    """One recording: a victim profile and every spy probe while it runs.

    - variant (Variant): defense configuration under test.
    - profile_name (str): the profile's name (the figure panel's label).
    - levels (str): the victim's per-window intensity profile.
    """

    variant: Variant
    profile_name: str
    levels: str

    @property
    def id(self: "Trial") -> str:
        """Returns the trial's directory name."""
        return self.profile_name

    def simulation(self: "Trial", batch: Path) -> sim.Simulation:
        """Returns the gem5 simulation that records this profile."""
        return sim.fingerprint(
            self.variant.spec,
            self.levels,
            len(self.levels),
            batch / self.id,
            None,
            dict(self.variant.overrides),
            dump_latency=True,
        )


def trials(config: LatencyConfig) -> List[Trial]:
    """Returns one trial per profile, in config order."""
    return [Trial(config.variant, n, lv) for n, lv in config.profiles]


def parse_samples(log_path: Union[str, Path]) -> List[List[int]]:
    """Returns the spy's [start_ns, latency_ns] pairs from a simulation log."""
    text = Path(log_path).read_text(encoding="utf-8", errors="replace")
    samples = [[int(t), int(lat)] for t, lat in _SAMPLE_LINE.findall(text)]
    if not samples:
        raise ValueError(f"no '[SPY] lat' lines in {log_path}")
    return samples


def parse_windows(log_path: Union[str, Path]) -> List[int]:
    """Returns each window's start time (ns since the first window)."""
    text = Path(log_path).read_text(encoding="utf-8", errors="replace")
    pairs = sorted((int(i), int(t)) for i, t in _WINDOW_LINE.findall(text))
    if not pairs:
        raise ValueError(f"no '[SPY] window' lines in {log_path}")
    return [t for _, t in pairs]


def parse_counts(log_path: Union[str, Path]) -> List[int]:
    """Returns the spy's per-window swap counts."""
    text = Path(log_path).read_text(encoding="utf-8", errors="replace")
    match = _TRACE_LINE.search(text)
    if match is None:
        raise ValueError(f"no '[SPY] trace:' line in {log_path}")
    return [int(x) for x in match.group(1).split()]


def parse_t0(log_path: Union[str, Path], window_ns: int) -> int:
    """Returns the absolute start of the spy's first window, in ns."""
    text = Path(log_path).read_text(encoding="utf-8", errors="replace")
    match = _FIRST_WINDOW_LINE.search(text)
    if match is None:
        raise ValueError(f"no '[SPY] End of first window' line in {log_path}")
    return int(match.group(1)) - window_ns


def parse_swaps(log_path: Union[str, Path]) -> Optional[List[Dict[str, int]]]:
    """Returns the swaps the RRS plugin logged, or None if it logged none.

    None (rather than an empty list) when the log has no plugin config line
    either, which means debug was off and nothing was recorded.
    """
    text = Path(log_path).read_text(encoding="utf-8", errors="replace")
    swaps = [
        {"bank": int(b), "src": int(s), "dst": int(d), "clk": int(c)}
        for b, s, d, c in _SWAP_LINE.findall(text)
    ]
    if not swaps and "[Ramulator::RRS] config:" not in text:
        return None
    return swaps


def run_trial(
    trial: Trial,
    batch: Path,
    force: bool = False,
    timeout: Optional[float] = None,
) -> Dict[str, Any]:
    """Runs a recording and stores its record; returns the record.

    A crashed simulation is recorded as failed (with its error) rather than
    raised.
    """
    trial_dir = batch / trial.id
    existing = results.load_record(trial_dir)
    if not force and existing is not None and existing["status"] == "ok":
        return existing

    simulation = trial.simulation(batch)
    record: Dict[str, Any] = {
        "schema": results.SCHEMA_VERSION,
        "experiment": EXPERIMENT,
        "trial": trial.id,
        "status": "failed",
        "error": None,
        "params": {
            "defense": trial.variant.defense,
            "overrides": dict(trial.variant.overrides),
            "profile": trial.profile_name,
            "levels": trial.levels,
            "txn_period_ns": trial.variant.spec.txn_period_ns,
        },
        "samples": None,
        "window_starts": None,
        "counts": None,
        "t0_ns": None,
        "swaps": None,
        "provenance": results.provenance(
            simulation.config_path,
            simulation.programs,
            simulation.guest_command,
        ),
    }
    try:
        simulation.run(timeout=timeout)
        samples = parse_samples(simulation.log_path)
        starts = parse_windows(simulation.log_path)
        counts = parse_counts(simulation.log_path)
        t0 = parse_t0(simulation.log_path, trial.variant.spec.txn_period_ns)
        swaps = parse_swaps(simulation.log_path)
    except (RuntimeError, ValueError) as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"
    else:
        record.update(
            status="ok",
            samples=samples,
            window_starts=starts,
            counts=counts,
            t0_ns=t0,
            swaps=swaps,
        )
    results.save_record(trial_dir, record)
    return record


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Records a single profile from the command line; returns the status."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--defense", default="rrs")
    parser.add_argument("--name", default="profile", help="panel label")
    parser.add_argument(
        "--levels", required=True, help="per-window levels, e.g. 01001101"
    )
    parser.add_argument("--batch", default="single")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)

    trial = Trial(
        Variant(get_defense(args.defense).name), args.name, args.levels
    )
    batch = results.batch_dir(EXPERIMENT, args.batch)
    record = run_trial(trial, batch, force=args.force)
    print(f"{trial.id}: {record['status']} -> {batch / trial.id}")
    if record["status"] != "ok":
        print(record["error"], file=sys.stderr)
        return 1
    print(f"sent   {' '.join(args.levels)}")
    print(f"counts {' '.join(str(c) for c in record['counts'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
