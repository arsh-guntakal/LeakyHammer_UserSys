"""One fingerprinting trial: one victim profile, one spy trace.

The covert channel asks whether two cooperating processes can send bits. This
experiment asks the side-channel question instead: a victim (a stand-in
"website") replays a fixed per-window activation profile, and a spy that only
times its own probes recovers a per-window swap-count trace. A classifier
(see "plot.py") then maps traces back to profiles. "main.py" runs a single
(profile, noise) trial and stores its trace; it also defines the config that
"run.py" and "plot.py" share.

Example, one trial from the command line:

    python -m leakyhammer.experiments.fingerprint.main \
        --defense rrs --name news --levels 012012012012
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

EXPERIMENT = "fingerprint"
"""Directory name under the results root."""

CONFIG_DIR = Path(__file__).parent / "configs"
"""Where named configs live."""

_CONFIG_KEYS = {"variant", "trace_len", "profiles", "noise_rates"}

_TRACE_LINE = re.compile(r"\[SPY\] trace:([0-9 ]*)")
"""The spy's own log line holding the per-window swap counts."""


@dataclass(frozen=True)
class FingerprintConfig:
    """A whole fingerprinting batch; one config file describes one batch.

    - name (str): batch name (the config file's stem).
    - variant (Variant): the defense (and any plugin overrides) under test.
    - trace_len (int): windows per trace; every profile is this long.
    - profiles (tuple[tuple[str, str], ...]): ordered (name, levels) pairs,
      the "websites". Each "levels" is a digit-per-window intensity string.
    - noise_rates (tuple[int, ...]): background-noise rates, one "visit" per
      rate; 0 is a clean visit. Several rates give several traces per profile.
    """

    name: str
    variant: Variant
    trace_len: int
    profiles: Tuple[Tuple[str, str], ...]
    noise_rates: Tuple[int, ...]


def load_config(config: Union[str, Path]) -> FingerprintConfig:
    """Loads a fingerprinting config by name or by file path."""
    name, raw = load_yaml_config(config, CONFIG_DIR, _CONFIG_KEYS)
    profiles_raw = raw.get("profiles")
    if not profiles_raw:
        raise ValueError(f"{name}: 'profiles' must list at least one entry")
    trace_len = int(raw.get("trace_len", 0))
    profiles: List[Tuple[str, str]] = []
    for pname, levels in dict(profiles_raw).items():
        levels = str(levels)
        if not trace_len:
            trace_len = len(levels)
        if len(levels) != trace_len:
            raise ValueError(
                f"{name}: profile '{pname}' has length {len(levels)}, "
                f"expected trace_len {trace_len}"
            )
        if any(c not in "012" for c in levels):
            raise ValueError(
                f"{name}: profile '{pname}' has a level outside 0-2: {levels}"
            )
        profiles.append((str(pname), levels))
    names = [p[0] for p in profiles]
    if len(set(names)) != len(names):
        raise ValueError(f"{name}: duplicate profile names {names}")
    variant = parse_variant(raw.get("variant") or {"defense": "rrs"})
    rates = tuple(int(r) for r in raw.get("noise_rates", [0]))
    if not rates:
        raise ValueError(f"{name}: 'noise_rates' must list at least one rate")
    return FingerprintConfig(name, variant, trace_len, tuple(profiles), rates)


@dataclass(frozen=True)
class Trial:
    """One visit: a victim profile recorded once, at one noise rate.

    - variant (Variant): defense configuration under test.
    - profile_name (str): the website's name (the label to recover).
    - levels (str): the victim's per-window intensity profile.
    - noise_rate (int): background-noise rate; 0 is a clean visit.
    - trace_len (int): windows in the trace.
    """

    variant: Variant
    profile_name: str
    levels: str
    noise_rate: int
    trace_len: int

    @property
    def id(self: "Trial") -> str:
        """Returns the trial's directory name."""
        return f"{self.profile_name}_r{self.noise_rate}"

    def simulation(self: "Trial", batch: Path) -> sim.Simulation:
        """Returns the gem5 simulation that runs this visit."""
        return sim.fingerprint(
            self.variant.spec,
            self.levels,
            self.trace_len,
            batch / self.id,
            self.noise_rate or None,
            dict(self.variant.overrides),
        )


def trials(config: FingerprintConfig) -> List[Trial]:
    """Returns every visit of a batch (profile x noise rate)."""
    found = []
    for name, levels in config.profiles:
        for rate in config.noise_rates:
            found.append(
                Trial(config.variant, name, levels, rate, config.trace_len)
            )
    return found


def parse_trace(log_path: Union[str, Path]) -> List[int]:
    """Returns the spy's per-window swap counts from a simulation log."""
    text = Path(log_path).read_text(encoding="utf-8", errors="replace")
    match = _TRACE_LINE.search(text)
    if match is None:
        raise ValueError(f"no '[SPY] trace:' line in {log_path}")
    return [int(x) for x in match.group(1).split()]


def run_trial(
    trial: Trial,
    batch: Path,
    force: bool = False,
    timeout: Optional[float] = None,
) -> Dict[str, Any]:
    """Runs a visit and stores its record; returns the record.

    A crashed simulation is recorded as failed (with its error) rather than
    raised, so one failure does not lose the rest of a batch.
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
            "noise_rate": trial.noise_rate,
            "trace_len": trial.trace_len,
            "txn_period_ns": trial.variant.spec.txn_period_ns,
        },
        "trace": None,
        "provenance": results.provenance(
            simulation.config_path,
            simulation.programs,
            simulation.guest_command,
        ),
    }
    try:
        simulation.run(timeout=timeout)
        trace = parse_trace(simulation.log_path)
    except (RuntimeError, ValueError) as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"
    else:
        record.update(status="ok", trace=trace)
    results.save_record(trial_dir, record)
    return record


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Runs a single visit from the command line; returns the exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--defense", default="rrs")
    parser.add_argument("--name", default="profile", help="website label")
    parser.add_argument(
        "--levels", required=True, help="per-window intensity digits, e.g. 012"
    )
    parser.add_argument("--noise-rate", type=int, default=0)
    parser.add_argument("--batch", default="single")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)

    spec = get_defense(args.defense)
    trial = Trial(
        Variant(spec.name),
        args.name,
        args.levels,
        args.noise_rate,
        len(args.levels),
    )
    batch = results.batch_dir(EXPERIMENT, args.batch)
    record = run_trial(trial, batch, force=args.force)
    print(f"{trial.id}: {record['status']} -> {batch / trial.id}")
    if record["status"] != "ok":
        print(record["error"], file=sys.stderr)
        return 1
    print(f"trace: {record['trace']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
