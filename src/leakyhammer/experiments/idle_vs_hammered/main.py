"""One trial: a latency probe's accesses with a bank hammered, or not.

A probe thread times back-to-back flushed loads in one bank while a second
thread hammers rows of another bank, or does nothing. A defense that leaks
through its mitigation shows stalls only in the hammered run; one that does not
shows the same stalls in both. Also defines the config "run.py" and "plot.py"
share. Example:

    python -m leakyhammer.experiments.idle_vs_hammered.main --config default \
        --defense prac --case hammered
"""

import argparse
import dataclasses
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from leakyhammer import defenses, metrics, results, sim
from leakyhammer.config import load_yaml_config

EXPERIMENT = "idle_vs_hammered"
"""Directory name under the results root."""

CONFIG_DIR = Path(__file__).parent / "configs"
"""Where named configs live."""

CASES = ("idle", "hammered")
"""The situations every defense is probed in."""

OVERLAP = "hammered_overlap"
"""The extra situation of a defense whose stall is limited to one bank index:
the probe shares the hammer's bank index."""

OVERLAP_PROBE_BANK = 3
"""The hammer's bank index, which the overlapping probe takes."""

_CONFIG_KEYS = {
    "accesses",
    "probe_rows",
    "hammer_rows",
    "stride",
    "defenses",
}

_OPTIONAL_KEYS = {"figure", "panel_inches"}

COUNTERS = (
    "prac_num_recovery",
    "tprac_num_tb_rfm",
    "dream_r_num_drfm",
    "dream_num_mitigation",
    "rss_num_swaps",
    "srs_num_swaps",
)
"""Plugin counters stored with a trial when its log has them."""


@dataclass(frozen=True)
class Case:
    """A defense to probe.

    - name (str): the defense's registry name (its Ramulator config).
    - label (str): the name drawn in the figure.
    - overrides (dict): Ramulator plugin parameters ("Plugin.param").
    - overlap (bool): also probe from the hammer's bank index.
    """

    name: str
    label: str
    overrides: Tuple[Tuple[str, Any], ...] = ()
    overlap: bool = False

    @property
    def kinds(self: "Case") -> Tuple[str, ...]:
        """Returns the situations this defense is probed in, in figure order."""
        return CASES + ((OVERLAP,) if self.overlap else ())


@dataclass(frozen=True)
class ProbeConfig:
    """What to probe and how.

    - name (str): batch name (the config file's stem).
    - accesses (int): timed accesses per trial.
    - probe_rows (int): rows the probe cycles through, enough that none of
      them reaches a back-off threshold on the probe's own activations.
    - hammer_rows (int): rows the hammer thread cycles through when hammering.
    - stride (int): row distance between hammered rows.
    - defenses (tuple[Case, ...]): defenses to probe, in figure order.
    - figure (str): the figure's file stem, before "-idle-vs-hammered".
    - panel_inches (float): the height of one subplot in the figure.
    """

    name: str
    accesses: int
    probe_rows: int
    hammer_rows: int
    stride: int
    defenses: Tuple[Case, ...]
    figure: str
    panel_inches: float


def load_config(config: Union[str, Path]) -> ProbeConfig:
    """Loads a config by name (from "configs/") or by file path."""
    name, raw = load_yaml_config(
        config, CONFIG_DIR, _CONFIG_KEYS | _OPTIONAL_KEYS
    )
    cases = tuple(
        Case(
            str(d["name"]),
            str(d["label"]),
            tuple(sorted((d.get("overrides") or {}).items())),
            bool(d.get("overlap", False)),
        )
        for d in raw["defenses"]
    )
    for case in cases:
        defenses.get_defense(case.name)
    return ProbeConfig(
        name,
        int(raw["accesses"]),
        int(raw["probe_rows"]),
        int(raw["hammer_rows"]),
        int(raw["stride"]),
        cases,
        str(
            raw.get(
                "figure",
                "-".join(c.label.lower().replace(" ", "-") for c in cases),
            )
        ),
        float(raw.get("panel_inches", 0.6)),
    )


def trial_name(defense: str, case: str) -> str:
    """Returns a trial's directory name."""
    if case not in (*CASES, OVERLAP):
        raise ValueError(f"Unknown case '{case}'")
    return f"{defense}_{case}"


def trial_names(config: ProbeConfig) -> List[str]:
    """Returns every trial a config needs, in figure order."""
    return [trial_name(c.name, k) for c in config.defenses for k in c.kinds]


def _read_counters(log: Path) -> Dict[str, int]:
    """Returns the plugin counters a log prints, leaving out absent ones."""
    found = {}
    for name in COUNTERS:
        try:
            found[name] = metrics.parse_counter(log, name)
        except ValueError:
            continue
    return found


def run_trial(
    config: ProbeConfig,
    case: Case,
    kind: str,
    batch: Path,
    force: bool = False,
) -> Dict[str, Any]:
    """Runs one probe trial and stores its record; returns the record.

    The record's "latencies" are the probe's per-access latencies in ns and
    "counters" the plugin counters (alerts, periodic RFMs). A crashed
    simulation is recorded as failed rather than raised.
    """
    name = trial_name(case.name, kind)
    out_dir = batch / name
    existing = results.load_record(out_dir)
    if not force and existing is not None and existing["status"] == "ok":
        return existing

    # The harness borrows the defense's Ramulator config to run under.
    harness = dataclasses.replace(
        defenses.get_defense("audit"),
        config_file=defenses.get_defense(case.name).config_file,
    )
    hammer_rows = config.hammer_rows if kind != "idle" else 0
    simulation = sim.probe(
        harness,
        out_dir,
        hammer_rows,
        config.accesses,
        config.probe_rows,
        config.stride,
        dict(case.overrides),
        OVERLAP_PROBE_BANK if kind == OVERLAP else 0,
    )
    record: Dict[str, Any] = {
        "schema": results.SCHEMA_VERSION,
        "experiment": EXPERIMENT,
        "trial": name,
        "status": "failed",
        "error": None,
        "params": {
            "defense": case.name,
            "case": kind,
            "accesses": config.accesses,
            "probe_rows": config.probe_rows,
            "hammer_rows": hammer_rows,
            "probe_bank": OVERLAP_PROBE_BANK if kind == OVERLAP else 0,
            "stride": config.stride,
            "overrides": dict(case.overrides),
        },
        "provenance": results.provenance(
            simulation.config_path,
            simulation.programs,
            simulation.guest_command,
        ),
        "latencies": [],
        "counters": {},
    }
    try:
        log = simulation.run()
        latencies = metrics.parse_probe_latencies(log)
        if len(latencies) != config.accesses:
            raise ValueError(
                f"the probe printed {len(latencies)} of {config.accesses} "
                "latencies"
            )
        record.update(
            status="ok", latencies=latencies, counters=_read_counters(log)
        )
    except (RuntimeError, ValueError) as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"
    results.save_record(out_dir, record)
    return record


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Runs one trial from the command line."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--config", required=True, help="config name or YAML path"
    )
    parser.add_argument("--defense", required=True)
    parser.add_argument("--case", required=True, choices=(*CASES, OVERLAP))
    parser.add_argument("--batch", default=None)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    matches = [c for c in config.defenses if c.name == args.defense]
    if not matches:
        raise ValueError(f"'{args.defense}' is not in {config.name}")
    batch = results.batch_dir(EXPERIMENT, args.batch or config.name)
    record = run_trial(config, matches[0], args.case, batch, args.force)
    print(f"{record['trial']}: {record['status']}")
    if record["status"] != "ok":
        print(f"  {record['error']}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
