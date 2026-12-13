"""One slowdown trial: a program run for a fixed instruction count.

Runs a staged SPEC benchmark under one memory-system configuration and records
the simulated time it took to commit the instructions. Slowdown is then a
ratio of those times, so every trial of a benchmark must do the same work. Also
defines the config "run.py" and "plot.py" share. Example:

    python -m leakyhammer.experiments.spec_slowdown.main \
        --benchmark mcf_r --args "inp.in 0" --defense dream
"""

import argparse
import copy
import hashlib
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Tuple, Union

import yaml

from leakyhammer import metrics, paths, results, sim, spec
from leakyhammer.config import load_yaml_config
from leakyhammer.defenses import DEFENSES

EXPERIMENT = "spec_slowdown"
"""Directory name under the results root."""

CONFIG_DIR = Path(__file__).parent / "configs"
"""Where named configs live."""

BASELINE = "baseline"
"""The memory system with no RowHammer defense; every slowdown is against it."""

BASELINE_CONFIG = "nomitig.yaml"
"""The Ramulator2 config of the baseline."""

ALLBANK_BASELINE = "baseline_allbank"
"""No defense, but with the controller and refresh scheme DREAM-C and RRS use.

The baseline refreshes with a delayed scheme and DREAM-C and RRS with an
all-bank one, which changes run time by itself. This control, DREAM-C's config
with its plugin removed, separates that from the mitigation."""

_CONFIG_KEYS = {
    "max_insts",
    "defenses",
    "benchmarks",
    "reference",
    "planned",
    "after_mean",
    "figure",
    "matched_controls",
}

FIGURES = ("grouped", "overview", "threshold")
"""Figure styles: grouped bars of everything, the paper-width overview, or the
geometric-mean slowdown against the RowHammer threshold."""

THRESHOLD_DEFENSES = ("dream", "prac", "tprac")
"""Defenses that can be run at a chosen RowHammer threshold."""

ACT_NS = 48
"""Row cycle time (tRC) in ns of the DDR5-3200AN preset, used to size TPRAC's
window."""

_THRESHOLD_NAME = re.compile(r"^(?P<base>[a-z_]+?)_trh(?P<trh>\d+)$")
"""A defense run at a chosen RowHammer threshold, e.g. "dream_trh250"."""


def split_threshold(defense: str) -> Tuple[str, Optional[int]]:
    """Returns ("dream", 250) for "dream_trh250" and (name, None) otherwise."""
    match = _THRESHOLD_NAME.match(defense)
    if match is None:
        return defense, None
    return match["base"], int(match["trh"])


@dataclass(frozen=True)
class Benchmark:
    """A staged program and how to start it.

    - name (str): its directory in "build/spec-binaries/" and its program name.
    - args (str): its command line after the program name; empty for a
      benchmark that is only drawn (not staged or run).
    """

    name: str
    args: str = ""


@dataclass(frozen=True)
class SlowdownConfig:
    """Which benchmarks to run under which defenses.

    - name (str): batch name (the config file's stem).
    - max_insts (int): committed instructions after which a run stops.
    - defenses (tuple[str, ...]): configurations to run, in bar order; it
      includes the reference every slowdown is divided by.
    - benchmarks (tuple[Benchmark, ...]): programs to run.
    - reference (str): the configuration that is 1.0x.
    - planned (tuple[str, ...]): series drawn as placeholders because they are
      not measured yet; they are never run.
    - after_mean (tuple[str, ...]): groups an overview draws after the
      geometric mean as placeholders (workloads not measured here).
    - figure (str): one of "FIGURES".
    - matched_controls (bool): divide each defense by its own no-defense
      system ("control") instead of by "reference".
    """

    name: str
    max_insts: int
    defenses: Tuple[str, ...]
    benchmarks: Tuple[Benchmark, ...]
    reference: str = BASELINE
    planned: Tuple[str, ...] = ()
    figure: str = "grouped"
    matched_controls: bool = False
    after_mean: Tuple[str, ...] = ()


def control(defense: str) -> str:
    """Returns the no-defense configuration a defense is compared against.

    The memory systems differ in more than the defense (controller, refresh
    scheme, and for PRAC the DRAM timings), so each technique is divided by
    the run of its own system without the defense, not by one shared baseline.
    DREAM-C and RRS use all-bank refresh; everything else, and the baseline
    itself, the delayed scheme.
    """
    base = split_threshold(defense)[0]
    if base in ("dream", "rrs", ALLBANK_BASELINE):
        return ALLBANK_BASELINE
    return BASELINE


def threshold_params(base: str, trh: int) -> Dict[str, Dict[str, Any]]:
    """Returns the plugin parameters that make "base" protect threshold "trh".

    Maps a plugin's name to its overridden parameters. The tracker's (DREAM-C's
    T_TH, PRAC's back-off) threshold is T_RH / 2. TPRAC uses PRAC's, and its
    timing-based RFM window is the time an attacker needs to issue that many
    activations to one row, so no counter can reach the threshold between two
    RFMs.
    """
    threshold = max(1, trh // 2)
    if base == "dream":
        return {"DREAM": {"threshold": threshold}}
    if base == "prac":
        return {"PRAC": {"abo_threshold": threshold}}
    return {
        "PRAC": {"abo_threshold": threshold},
        "TPRAC": {"tb_rfm_window_ns": threshold * ACT_NS},
    }


def check_defense(defense: str) -> None:
    """Raises "ValueError" unless "defense" names a configuration."""
    base, trh = split_threshold(defense)
    if trh is not None and base not in THRESHOLD_DEFENSES:
        raise ValueError(
            f"'{defense}': only {THRESHOLD_DEFENSES} take a RowHammer threshold"
        )
    if base not in (BASELINE, ALLBANK_BASELINE) and base not in DEFENSES:
        raise ValueError(
            f"Unknown defense '{defense}'; choose '{BASELINE}', "
            f"'{ALLBANK_BASELINE}' or one of {sorted(DEFENSES)}"
        )


def _threshold_config(base: str, trh: int, out_dir: Path) -> Path:
    """Writes a defense's config with its threshold set; returns its path."""
    config = copy.deepcopy(
        yaml.safe_load(DEFENSES[base].config_path.read_text(encoding="utf-8"))
    )
    plugins = config["MemorySystem"]["BHDRAMController"]["plugins"]
    for impl, params in threshold_params(base, trh).items():
        (plugin,) = [
            p["ControllerPlugin"]
            for p in plugins
            if p.get("ControllerPlugin", {}).get("impl") == impl
        ]
        unknown = sorted(set(params) - set(plugin))
        if unknown:
            raise ValueError(f"{impl} has no parameter(s) {unknown}")
        plugin.update(params)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "ramulator.yaml"
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return path


def config_path(defense: str, out_dir: Path) -> Path:
    """Returns the Ramulator2 config of a configuration.

    The all-bank control is written to "<out_dir>/ramulator.yaml", so no
    tracked file changes.
    """
    check_defense(defense)
    base, trh = split_threshold(defense)
    if trh is not None:
        return _threshold_config(base, trh, out_dir)
    if defense == BASELINE:
        return paths.RAMULATOR_CONFIG_DIR / BASELINE_CONFIG
    if defense != ALLBANK_BASELINE:
        return DEFENSES[defense].config_path
    config = yaml.safe_load(
        DEFENSES["dream"].config_path.read_text(encoding="utf-8")
    )
    config = copy.deepcopy(config)
    del config["MemorySystem"]["BHDRAMController"]["plugins"]
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "ramulator.yaml"
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return path


def load_config(config: Union[str, Path]) -> SlowdownConfig:
    """Loads a slowdown config by name (from "configs/") or by file path."""
    name, raw = load_yaml_config(config, CONFIG_DIR, _CONFIG_KEYS)
    defenses = tuple(str(d) for d in raw.get("defenses", []))
    reference = str(raw.get("reference", BASELINE))
    if reference not in defenses:
        raise ValueError(f"{name}: 'defenses' must include '{reference}'")
    figure = str(raw.get("figure", "grouped"))
    if figure not in FIGURES:
        raise ValueError(f"{name}: figure '{figure}' is not in {FIGURES}")
    for defense in defenses:
        check_defense(defense)
    matched = bool(raw.get("matched_controls", False))
    if matched:
        missing = {control(d) for d in defenses} - set(defenses)
        if missing:
            raise ValueError(
                f"{name}: 'defenses' must include {sorted(missing)}"
            )
    if not raw.get("benchmarks"):
        raise ValueError(f"{name}: 'benchmarks' must list at least one entry")
    benchmarks = tuple(
        Benchmark(b["name"], str(b.get("args", ""))) for b in raw["benchmarks"]
    )
    return SlowdownConfig(
        name,
        int(raw["max_insts"]),
        defenses,
        benchmarks,
        reference,
        tuple(str(d) for d in raw.get("planned", [])),
        figure,
        matched,
        tuple(str(g) for g in raw.get("after_mean", [])),
    )


def trial_name(benchmark: str, defense: str) -> str:
    """Returns a trial's directory name."""
    return f"{benchmark}_{defense}"


def work_dir(batch: Path, benchmark: str, defense: str) -> Path:
    """Returns the private directory a trial's program runs in.

    A private copy keeps concurrent trials from sharing files the program
    writes. Its path is copied onto the simulated stack, and the length of that
    path changes simulated time by up to 0.5%, so every configuration of a
    benchmark must get a path of the same length: the defense is named by a
    fixed-width hash, never by its own name.
    """
    tag = hashlib.sha1(defense.encode()).hexdigest()[:8]
    return batch / "work" / f"{benchmark}_{tag}"


def run_trial(
    benchmark: Benchmark,
    defense: str,
    max_insts: int,
    batch: Path,
    force: bool = False,
    timeout: Optional[float] = None,
) -> Dict[str, Any]:
    """Runs one trial and stores its record; returns the record.

    A benchmark without "args" uses the arguments staged beside its program,
    taken from SPEC's own run directory. "timeout" bounds the host seconds a
    simulation may take; one that exceeds it is stored as failed.

    A run that crashed, left no statistics, or stopped before the instruction
    cap (the program failed, e.g. for a missing input) is stored as failed:
    its time would not be comparable.
    """
    name = trial_name(benchmark.name, defense)
    out_dir = batch / name
    existing = results.load_record(out_dir)
    if not force and existing is not None and existing["status"] == "ok":
        return existing

    staged = paths.SPEC_BIN_DIR / benchmark.name
    work = work_dir(batch, benchmark.name, defense)
    if work.exists():
        shutil.rmtree(work)
    shutil.copytree(staged, work)
    args = benchmark.args or (staged / spec.ARGS_FILE).read_text().strip()
    stdin_file = staged / spec.STDIN_FILE
    stdin = stdin_file.read_text().strip() if stdin_file.is_file() else ""
    simulation = sim.program(
        config_path(defense, out_dir),
        work / benchmark.name,
        args,
        out_dir,
        max_insts,
        stdin,
    )
    record: Dict[str, Any] = {
        "schema": results.SCHEMA_VERSION,
        "experiment": EXPERIMENT,
        "trial": name,
        "status": "failed",
        "error": None,
        "params": {
            "benchmark": benchmark.name,
            "args": args,
            "defense": defense,
            "max_insts": max_insts,
        },
        "sim_seconds": None,
        "insts": None,
        "provenance": results.provenance(
            simulation.config_path,
            simulation.programs,
            simulation.guest_command,
        ),
    }
    try:
        simulation.run(timeout=timeout)
        stats = metrics.parse_sim_stats(out_dir / "m5out" / "stats.txt")
        if stats["simInsts"] < max_insts:
            raise ValueError(
                f"stopped after {int(stats['simInsts'])} of {max_insts} "
                f"instructions (if the program could not read its inputs: gem5 "
                f"redirects guest paths under /tmp); see {simulation.log_path}"
            )
    except (
        RuntimeError,
        ValueError,
        KeyError,
        subprocess.TimeoutExpired,
    ) as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"
    else:
        record.update(
            status="ok",
            sim_seconds=stats["simSeconds"],
            insts=int(stats["simInsts"]),
        )
    finally:
        shutil.rmtree(work, ignore_errors=True)
    results.save_record(out_dir, record)
    return record


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Runs one trial from the command line."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--benchmark", required=True, help="staged program name"
    )
    parser.add_argument("--args", default="", help="the program's command line")
    parser.add_argument("--defense", default=BASELINE)
    parser.add_argument("--max-insts", type=int, default=1000000)
    parser.add_argument("--batch", default="single")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)

    batch = results.batch_dir(EXPERIMENT, args.batch)
    record = run_trial(
        Benchmark(args.benchmark, args.args),
        args.defense,
        args.max_insts,
        batch,
        args.force,
    )
    name = trial_name(args.benchmark, args.defense)
    if record["status"] != "ok":
        print(f"{name}: FAILED: {record['error']}", file=sys.stderr)
        return 1
    seconds, insts = record["sim_seconds"], record["insts"]
    print(f"{name}: {seconds:.6f} s for {insts} instructions")
    return 0


if __name__ == "__main__":
    sys.exit(main())
