"""One trial: the highest row count over time, for a program or a hammer.

A DREAM plugin's auditor counts every row's activations since the row was
last mitigated, independently of the tracker, and prints the highest of them
at a fixed interval. A trial runs one workload, a SPEC program or a hammer of
N rows from one thread, and stores that series. Also defines the config
"run.py" and "plot.py" share. Example:

    python -m leakyhammer.experiments.row_count_timeline.main --config dream_r \
        --trial hammer_rows2
"""

import argparse
import dataclasses
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from leakyhammer import defenses, metrics, paths, results, sim, spec
from leakyhammer.config import load_yaml_config

EXPERIMENT = "row_count_timeline"
"""Directory name under the results root."""

CONFIG_DIR = Path(__file__).parent / "configs"
"""Where named configs live."""

_CONFIG_KEYS = {
    "defense",
    "benchmark",
    "max_insts",
    "rows",
    "accesses",
    "stride",
    "trace_ns",
    "window_ns",
}

_OPTIONAL_KEYS = {"label", "overrides"}

TCK_NS = 0.625
"""DDR5-3200AN's clock period, in ns."""

WINDOW_PLUGIN = "DREAMR"
"""The plugin that forgets counts at "window_ns"; the others forget at their
own reset period."""


@dataclass(frozen=True)
class TimelineConfig:
    """What to trace.

    - name (str): batch name (the config file's stem).
    - defense (str): the defense whose auditor is read.
    - benchmark (str): the staged SPEC program, run for "max_insts".
    - rows (tuple[int, ...]): rows hammered by the one hammer thread, one
      trial per entry.
    - accesses, stride: the hammer's accesses and row stride.
    - trace_ns (int): the interval of the auditor's samples.
    - window_ns (int): the refresh window the auditor forgets counts at (read
      by DREAM-R; DREAM-C forgets at its own "reset_period_ns").
    - label (str): the defense's name in the figure.
    - overrides (tuple[tuple[str, Any], ...]): the plugin's parameters to
      change (the threshold, the vertical sharing), as sorted pairs.
    """

    name: str
    defense: str
    benchmark: str
    max_insts: int
    rows: Tuple[int, ...]
    accesses: int
    stride: int
    trace_ns: int
    window_ns: int
    label: str
    overrides: Tuple[Tuple[str, Any], ...]


def load_config(config: Union[str, Path]) -> TimelineConfig:
    """Loads a config by name (from "configs/") or by file path."""
    name, raw = load_yaml_config(
        config, CONFIG_DIR, _CONFIG_KEYS | _OPTIONAL_KEYS
    )
    missing = sorted(_CONFIG_KEYS - set(raw))
    if missing:
        raise ValueError(f"{name}: missing key(s) {missing}")
    if not raw["rows"]:
        raise ValueError(f"{name}: 'rows' must list at least one entry")
    defenses.get_defense(raw["defense"])
    default_label = str(raw["defense"]).upper().replace("_", "-")
    return TimelineConfig(
        name,
        str(raw["defense"]),
        str(raw["benchmark"]),
        int(raw["max_insts"]),
        tuple(int(r) for r in raw["rows"]),
        int(raw["accesses"]),
        int(raw["stride"]),
        int(raw["trace_ns"]),
        int(raw["window_ns"]),
        str(raw.get("label", default_label)),
        tuple(sorted((raw.get("overrides") or {}).items())),
    )


def spec_trial_name(config: TimelineConfig) -> str:
    """Returns the SPEC trial's directory name."""
    return f"spec_{config.benchmark}"


def hammer_trial_name(rows: int) -> str:
    """Returns a hammer trial's directory name."""
    return f"hammer_rows{rows}"


def trial_names(config: TimelineConfig) -> List[str]:
    """Returns every trial of a config, in figure order."""
    return [spec_trial_name(config)] + [
        hammer_trial_name(r) for r in config.rows
    ]


def _overrides(config: TimelineConfig) -> Dict[str, Any]:
    """Returns the plugin parameters that make the auditor print a series."""
    plugin = defenses.get_defense(config.defense).plugin_impl
    values: Dict[str, Any] = dict(config.overrides)
    values["audit_trace_ns"] = config.trace_ns
    if plugin == WINDOW_PLUGIN:
        values["audit_window_ns"] = config.window_ns
    return {f"{plugin}.{key}": value for key, value in values.items()}


def _finish(
    out_dir: Path, record: Dict[str, Any], simulation: sim.Simulation
) -> Dict[str, Any]:
    """Runs a simulation, stores its samples in "record" and saves it."""
    try:
        log = simulation.run()
        samples = metrics.parse_max_row_trace(log)
        record.update(
            status="ok",
            clocks=[s[0] for s in samples],
            current=[s[1] for s in samples],
            peak=[s[2] for s in samples],
        )
    except (RuntimeError, ValueError) as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"
    results.save_record(out_dir, record)
    return record


def _new_record(
    name: str, params: Dict[str, Any], simulation: sim.Simulation
) -> Dict[str, Any]:
    """Returns a failed record with everything a result depends on."""
    return {
        "schema": results.SCHEMA_VERSION,
        "experiment": EXPERIMENT,
        "trial": name,
        "status": "failed",
        "error": None,
        "params": params,
        "tck_ns": TCK_NS,
        "provenance": results.provenance(
            simulation.config_path,
            simulation.programs,
            simulation.guest_command,
        ),
        "clocks": [],
        "current": [],
        "peak": [],
    }


def run_hammer(
    config: TimelineConfig, rows: int, batch: Path, force: bool = False
) -> Dict[str, Any]:
    """Runs one hammer of "rows" rows from one thread; returns its record."""
    name = hammer_trial_name(rows)
    out_dir = batch / name
    existing = results.load_record(out_dir)
    if not force and existing is not None and existing["status"] == "ok":
        return existing

    harness = dataclasses.replace(
        defenses.get_defense("audit"),
        config_file=defenses.get_defense(config.defense).config_file,
    )
    simulation = sim.hammer(
        harness,
        out_dir,
        rows,
        config.accesses,
        config.stride,
        1,
        _overrides(config),
    )
    params = {
        "defense": config.defense,
        "kind": "hammer",
        "rows": rows,
        "accesses": config.accesses,
        "stride": config.stride,
        "threads": 1,
        "trace_ns": config.trace_ns,
        "window_ns": config.window_ns,
    }
    return _finish(out_dir, _new_record(name, params, simulation), simulation)


def run_spec(
    config: TimelineConfig, batch: Path, force: bool = False
) -> Dict[str, Any]:
    """Runs the SPEC program for "max_insts" instructions; returns its record.

    The program runs from a private copy of its staged directory, which holds
    the input files it reads, and the copy is removed afterwards.
    """
    name = spec_trial_name(config)
    out_dir = batch / name
    existing = results.load_record(out_dir)
    if not force and existing is not None and existing["status"] == "ok":
        return existing

    staged = paths.SPEC_BIN_DIR / config.benchmark
    work = batch / "work" / config.benchmark
    if work.exists():
        shutil.rmtree(work)
    shutil.copytree(staged, work)
    args = (staged / spec.ARGS_FILE).read_text(encoding="utf-8").strip()
    stdin_file = staged / spec.STDIN_FILE
    stdin = (
        stdin_file.read_text(encoding="utf-8").strip()
        if stdin_file.is_file()
        else ""
    )
    defense = defenses.get_defense(config.defense)
    simulation = sim.program(
        sim.effective_config(defense, out_dir, _overrides(config)),
        work / config.benchmark,
        args,
        out_dir,
        config.max_insts,
        stdin,
    )
    params = {
        "defense": config.defense,
        "kind": "spec",
        "benchmark": config.benchmark,
        "args": args,
        "max_insts": config.max_insts,
        "trace_ns": config.trace_ns,
        "window_ns": config.window_ns,
    }
    try:
        return _finish(
            out_dir, _new_record(name, params, simulation), simulation
        )
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Runs one trial from the command line."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--config", required=True, help="config name or YAML path"
    )
    parser.add_argument(
        "--trial", required=True, help="spec_<program> or hammer_rows<N>"
    )
    parser.add_argument("--batch", default=None)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    batch = results.batch_dir(EXPERIMENT, args.batch or config.name)
    if args.trial == spec_trial_name(config):
        record = run_spec(config, batch, args.force)
    else:
        rows = [r for r in config.rows if hammer_trial_name(r) == args.trial]
        if not rows:
            raise ValueError(
                f"Unknown trial '{args.trial}'; choose from "
                f"{trial_names(config)}"
            )
        record = run_hammer(config, rows[0], batch, args.force)
    print(f"{record['trial']}: {record['status']}")
    if record["status"] != "ok":
        print(f"  {record['error']}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
