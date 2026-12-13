"""One fidelity trial: a stress hammer, or a replay of a defense's protocol.

Two kinds of trial answer two questions about a defense. A hammer trial runs
the audit harness (two cores activating N rows of one bank round-robin) and
reads the plugin's own statistic for the most activations any row received
since its last mitigation, with the defense on and with its trigger set so
high that nothing is mitigated. A protocol trial runs the proof of concept
with the plugin's debug output on and replays it against the specified
protocol. Also defines the config "run.py" and "plot.py" share. Example:

    python -m leakyhammer.experiments.fidelity.main --config prac
"""

import argparse
import dataclasses
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from leakyhammer import defenses, metrics, results, sim
from leakyhammer.config import load_yaml_config

EXPERIMENT = "fidelity"
"""Directory name under the results root."""

CONFIG_DIR = Path(__file__).parent / "configs"
"""Where named configs live."""

_CONFIG_KEYS = {
    "defense",
    "plugin",
    "threshold_param",
    "threshold",
    "off_threshold",
    "bound_slack",
    "peak_counter",
    "protocol",
    "rows",
    "accesses",
    "stride",
    "threads",
    "timeline_rows",
    "timeline_threads",
    "timeline_accesses",
    "timeline_stride",
    "timeline_kind",
    "timeline_overrides",
}

_OPTIONAL_KEYS = {"timeline_kind", "timeline_overrides"}
"""Keys a config may leave out."""

TIMELINE_KINDS = ("abo", "tb_rfm")
"""Timeline figures: a back-off defense's alerts, or periodic RFMs."""

PROTOCOL_TRIAL = "protocol"
"""Name of the protocol trial's directory."""

TIMELINE_TRIAL = "timeline"
"""Name of the timeline trial's directory."""

VARIANTS = ("off", "on")
"""Hammer variants: the defense never triggers, and the defense as tracked."""

TCK_NS = 0.625
"""DDR5-3200AN's clock period, in ns."""

ABO_ACT_NS = 180
"""How long the controller may keep working after the alert (tABO_ACT)."""

ABO_ACT_MAX = 3
"""Activations the specification allows in that time (ABO_ACT)."""

RECOVERY_RFMS = 4
"""RFMab commands per rank in the recovery (PRAC-4, the spec's default)."""

BANKS = 64
"""Banks the recovery mitigates: 2 ranks of 32."""

LOST_LINE_SLACK = 0.99
"""Fraction of a recovery's mitigation lines that must survive guest output
cutting some of them; the simulator and the guest share one stream."""


@dataclass(frozen=True)
class FidelityConfig:
    """What to check about one defense.

    - name (str): batch name (the config file's stem).
    - defense (str): the defense under check.
    - plugin (str): its controller plugin's "impl", whose parameters are
      overridden.
    - threshold_param (str): the plugin parameter that triggers a mitigation.
    - threshold (int): its tracked value.
    - off_threshold (int): a value nothing reaches, which turns the defense off.
    - bound_slack (int): activations beyond the threshold the specification
      allows a row before it is mitigated.
    - peak_counter (str): the plugin statistic holding the most activations a
      row received since its last mitigation.
    - protocol (str): which protocol replay to run ("abo").
    - rows, accesses, stride, threads: the hammer's rows per thread, accesses
      per thread, row stride and thread count (one CPU each).
    - timeline_rows, timeline_threads, timeline_accesses, timeline_stride: the
      same for the timeline trial, which logs every activation of a few rows.
    - timeline_kind (str): "abo" for a defense that raises alerts, "tb_rfm"
      for one that mitigates on a timer (TPRAC).
    - timeline_overrides (tuple): plugin parameters ("Plugin.param", value) the
      timeline trial sets, such as the timer's window.
    - protocol "none" and an empty "rows" leave out the replay and the sweep.
    """

    name: str
    defense: str
    plugin: str
    threshold_param: str
    threshold: int
    off_threshold: int
    bound_slack: int
    peak_counter: str
    protocol: str
    rows: Tuple[int, ...]
    accesses: int
    stride: int
    threads: int
    timeline_rows: int
    timeline_threads: int
    timeline_accesses: int
    timeline_stride: int
    timeline_kind: str = "abo"
    timeline_overrides: Tuple[Tuple[str, Any], ...] = ()

    @property
    def bound(self: "FidelityConfig") -> int:
        """Returns the most activations a row may get unmitigated."""
        return self.threshold + self.bound_slack


def load_config(config: Union[str, Path]) -> FidelityConfig:
    """Loads a fidelity config by name or by file path."""
    name, raw = load_yaml_config(config, CONFIG_DIR, _CONFIG_KEYS)
    missing = sorted(_CONFIG_KEYS - _OPTIONAL_KEYS - set(raw))
    if missing:
        raise ValueError(f"{name}: missing key(s) {missing}")
    if raw["protocol"] not in ("abo", "none"):
        raise ValueError(f"{name}: unknown protocol '{raw['protocol']}'")
    if not raw["rows"] and raw["protocol"] != "none":
        raise ValueError(f"{name}: 'rows' must list at least one entry")
    kind = str(raw.get("timeline_kind", "abo"))
    if kind not in TIMELINE_KINDS:
        raise ValueError(
            f"{name}: timeline_kind '{kind}' not in {TIMELINE_KINDS}"
        )
    defenses.get_defense(raw["defense"])
    return FidelityConfig(
        name,
        str(raw["defense"]),
        str(raw["plugin"]),
        str(raw["threshold_param"]),
        int(raw["threshold"]),
        int(raw["off_threshold"]),
        int(raw["bound_slack"]),
        str(raw["peak_counter"]),
        str(raw["protocol"]),
        tuple(int(r) for r in raw["rows"]),
        int(raw["accesses"]),
        int(raw["stride"]),
        int(raw["threads"]),
        int(raw["timeline_rows"]),
        int(raw["timeline_threads"]),
        int(raw["timeline_accesses"]),
        int(raw["timeline_stride"]),
        kind,
        tuple(sorted((raw.get("timeline_overrides") or {}).items())),
    )


def hammer_trial_name(variant: str, rows: int) -> str:
    """Returns a hammer trial's directory name."""
    return f"hammer_{variant}_rows{rows}"


def trial_names(config: FidelityConfig) -> List[str]:
    """Returns every trial of a config, hammer trials first."""
    names = [hammer_trial_name(v, r) for r in config.rows for v in VARIANTS]
    protocol = [PROTOCOL_TRIAL] if config.protocol != "none" else []
    return [*names, *protocol, TIMELINE_TRIAL]


def _record(
    name: str,
    params: Dict[str, Any],
    simulation: sim.Simulation,
) -> Dict[str, Any]:
    """Returns a failed record with everything a result depends on."""
    return {
        "schema": results.SCHEMA_VERSION,
        "experiment": EXPERIMENT,
        "trial": name,
        "status": "failed",
        "error": None,
        "params": params,
        "provenance": results.provenance(
            simulation.config_path,
            simulation.programs,
            simulation.guest_command,
        ),
    }


def run_hammer(
    config: FidelityConfig,
    variant: str,
    rows: int,
    batch: Path,
    force: bool = False,
) -> Dict[str, Any]:
    """Runs one stress hammer and stores its record; returns the record.

    The record's "peak" is the plugin's statistic: the most activations any
    row received since its last mitigation. A crashed simulation is recorded
    as failed rather than raised.
    """
    if variant not in VARIANTS:
        raise ValueError(f"Unknown variant '{variant}'; choose from {VARIANTS}")
    name = hammer_trial_name(variant, rows)
    out_dir = batch / name
    existing = results.load_record(out_dir)
    if not force and existing is not None and existing["status"] == "ok":
        return existing

    threshold = config.threshold if variant == "on" else config.off_threshold
    # The harness borrows the defense's Ramulator config to run under.
    harness = dataclasses.replace(
        defenses.get_defense("audit"),
        config_file=defenses.get_defense(config.defense).config_file,
    )
    key = f"{config.plugin}.{config.threshold_param}"
    simulation = sim.hammer(
        harness,
        out_dir,
        rows,
        config.accesses,
        config.stride,
        config.threads,
        {key: threshold},
    )
    record = _record(
        name,
        {
            "defense": config.defense,
            "variant": variant,
            "rows": rows,
            "accesses": config.accesses,
            "stride": config.stride,
            "threads": config.threads,
            config.threshold_param: threshold,
        },
        simulation,
    )
    record["peak"] = None
    try:
        log = simulation.run()
        record.update(
            status="ok", peak=metrics.parse_counter(log, config.peak_counter)
        )
    except (RuntimeError, ValueError) as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"
    results.save_record(out_dir, record)
    return record


def _spread(values: Sequence[float]) -> str:
    """Returns "a" for one value and "a to b" for a range."""
    low, high = min(values), max(values)
    return f"{low:g}" if low == high else f"{low:g} to {high:g}"


def check_back_offs(
    trace: metrics.AboTrace, timings: Dict[str, int], threshold: int
) -> List[Dict[str, Any]]:
    """Checks each back-off of a PRAC trace against the specified protocol.

    Returns one entry per property: its name, what the specification says,
    what was measured, and how many of the back-offs satisfied it.
    """
    episodes = trace.episodes
    rfm = timings["nRFM1"]
    window = [(e.recovery_clk - e.assert_clk) * TCK_NS for e in episodes]
    recovery = [e.delay_clk - e.recovery_clk + rfm for e in episodes]
    mitigations = RECOVERY_RFMS * BANKS
    checks = [
        (
            "First alert at the threshold",
            f"count {threshold}",
            f"count {episodes[0].trigger_count}" if episodes else "no alert",
            [e.trigger_count == threshold for e in episodes[:1]],
        ),
        (
            "Later alerts at the threshold or more",
            f">= {threshold}",
            _spread([e.trigger_count for e in episodes]) if episodes else "-",
            [e.trigger_count >= threshold for e in episodes],
        ),
        (
            "Alert to recovery",
            f"{ABO_ACT_NS} ns",
            f"{_spread(window)} ns" if episodes else "-",
            [w == ABO_ACT_NS for w in window],
        ),
        (
            "Activations in that window",
            f"<= {ABO_ACT_MAX}",
            _spread([e.window_acts for e in episodes]) if episodes else "-",
            [e.window_acts <= ABO_ACT_MAX for e in episodes],
        ),
        (
            "Recovery length",
            f">= {RECOVERY_RFMS} x tRFMab",
            (
                f"{_spread([c * TCK_NS for c in recovery])} ns"
                if episodes
                else "-"
            ),
            [c >= RECOVERY_RFMS * rfm for c in recovery],
        ),
        (
            "Mitigations per recovery",
            f"{RECOVERY_RFMS} x {BANKS} = {mitigations}",
            (
                _spread([e.recovery_mitigations for e in episodes])
                if episodes
                else "-"
            ),
            [
                LOST_LINE_SLACK * mitigations
                <= e.recovery_mitigations
                <= mitigations
                for e in episodes
            ],
        ),
        (
            "Hottest row mitigated",
            "count >= alert's",
            "yes" if episodes else "-",
            [e.recovery_max_count >= e.trigger_count for e in episodes],
        ),
        (
            "Activations in the delay",
            f"{RECOVERY_RFMS}",
            _spread([e.delay_acts for e in episodes]) if episodes else "-",
            [e.delay_acts == RECOVERY_RFMS for e in episodes],
        ),
    ]
    return [
        {
            "property": name,
            "spec": spec,
            "measured": measured,
            "passed": sum(oks),
            "total": len(oks),
        }
        for name, spec, measured, oks in checks
    ]


def run_protocol(
    config: FidelityConfig, batch: Path, force: bool = False
) -> Dict[str, Any]:
    """Replays one proof of concept against the protocol and stores the record.

    The record holds every back-off ("episodes", in clocks) and the checks.
    A run with no complete back-off is recorded as failed: nothing was
    checked.
    """
    out_dir = batch / PROTOCOL_TRIAL
    existing = results.load_record(out_dir)
    if not force and existing is not None and existing["status"] == "ok":
        return existing

    defense = defenses.get_defense(config.defense)
    simulation = sim.poc(
        defense,
        out_dir,
        {
            f"{config.plugin}.debug": True,
            f"{config.plugin}.{config.threshold_param}": config.threshold,
        },
    )
    record = _record(
        PROTOCOL_TRIAL,
        {
            "defense": config.defense,
            "protocol": config.protocol,
            config.threshold_param: config.threshold,
        },
        simulation,
    )
    record.update(episodes=[], incomplete=None, checks=[], tck_ns=TCK_NS)
    try:
        log = simulation.run()
        trace = metrics.parse_abo_trace(log)
        timings = metrics.parse_dram_timings(log)
        if not trace.episodes:
            raise ValueError("the run raised no complete back-off")
        record.update(
            status="ok",
            episodes=[dataclasses.asdict(e) for e in trace.episodes],
            incomplete=trace.incomplete,
            timings=timings,
            checks=check_back_offs(trace, timings, config.threshold),
        )
    except (RuntimeError, ValueError) as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"
    results.save_record(out_dir, record)
    return record


def run_timeline(
    config: FidelityConfig, batch: Path, force: bool = False
) -> Dict[str, Any]:
    """Runs a short hammer with debug output and stores a row's timeline.

    The record keeps every activation and mitigation of the hammered rows
    ("events", as [kind, row, count, clk]) and every back-off ("episodes", in
    clocks), so a figure can draw each row's counter against the alerts and
    stalls. Hammering from one thread keeps the hammered rows to exactly
    "timeline_rows" of them.
    """
    out_dir = batch / TIMELINE_TRIAL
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
        config.timeline_rows,
        config.timeline_accesses,
        config.timeline_stride,
        config.timeline_threads,
        _timeline_overrides(config),
    )
    record = _record(
        TIMELINE_TRIAL,
        {
            "defense": config.defense,
            "rows": config.timeline_rows,
            "accesses": config.timeline_accesses,
            "stride": config.timeline_stride,
            "threads": config.timeline_threads,
            config.threshold_param: config.threshold,
            "kind": config.timeline_kind,
            "overrides": dict(config.timeline_overrides),
        },
        simulation,
    )
    record.update(
        kind=config.timeline_kind,
        bank=None,
        rows=[],
        events=[],
        episodes=[],
        tck_ns=TCK_NS,
    )
    try:
        log = simulation.run()
        record.update(_timeline(log, config))
        record["status"] = "ok"
    except (RuntimeError, ValueError) as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"
    results.save_record(out_dir, record)
    return record


def _timeline_overrides(config: FidelityConfig) -> Dict[str, Any]:
    """Returns the plugin parameters a timeline trial runs with."""
    overrides: Dict[str, Any] = {
        f"{config.plugin}.debug": True,
        f"{config.plugin}.{config.threshold_param}": config.threshold,
    }
    if config.timeline_kind == "tb_rfm":
        overrides["TPRAC.debug"] = True
    overrides.update(dict(config.timeline_overrides))
    return overrides


def _timeline(log: Path, config: FidelityConfig) -> Dict[str, Any]:
    """Returns the hammered rows' events and the back-offs of a debug log."""
    events = metrics.parse_row_events(log)
    activations = [e for e in events if e.kind == "ACT"]
    if not activations:
        raise ValueError("the run logged no activation with a timestamp")
    # The hammer's rows are the ones with the most activations.
    busiest: Dict[Any, int] = {}
    for e in activations:
        busiest[(e.bank, e.row)] = busiest.get((e.bank, e.row), 0) + 1
    ranked = sorted(busiest, key=lambda k: -busiest[k])[: config.timeline_rows]
    bank = ranked[0][0]
    rows = sorted(row for b, row in ranked if b == bank)
    mine = [e for e in events if e.bank == bank and e.row in rows]
    # The hammer starts when its rows first count one; an activation of a row
    # before that is the program's own start-up touching its memory.
    start = min(e.clk for e in mine if e.kind == "ACT" and e.count == 1)
    found: Dict[str, Any] = {
        "bank": bank,
        "rows": rows,
        "events": [
            [e.kind, e.row, e.count, e.clk] for e in mine if e.clk >= start
        ],
        "timings": metrics.parse_dram_timings(log),
    }
    if config.timeline_kind == "tb_rfm":
        trace = metrics.parse_tb_rfm_trace(log)
        found["window_ns"] = trace.window_ns
        found["alerts"] = metrics.parse_counter(log, "prac_num_recovery")
        if not any(e[0] == "RFM" for e in found["events"]):
            raise ValueError("no timing-based RFM mitigated a hammered row")
        return found
    trace_abo = metrics.parse_abo_trace(log)
    if not trace_abo.episodes:
        raise ValueError("the run raised no complete back-off")
    found["episodes"] = [dataclasses.asdict(e) for e in trace_abo.episodes]
    return found


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Runs one trial from the command line."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--config", required=True)
    parser.add_argument(
        "--trial",
        default=PROTOCOL_TRIAL,
        help="a trial name, e.g. hammer_on_rows16 (default: protocol)",
    )
    parser.add_argument("--batch", default=None)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    batch = results.batch_dir(EXPERIMENT, args.batch or config.name)
    if args.trial == PROTOCOL_TRIAL:
        record = run_protocol(config, batch, args.force)
    elif args.trial == TIMELINE_TRIAL:
        record = run_timeline(config, batch, args.force)
    else:
        _, variant, rows = args.trial.split("_")
        record = run_hammer(
            config, variant, int(rows[len("rows") :]), batch, args.force
        )
    print(f"{record['trial']}: {record['status']}")
    if record["status"] != "ok":
        print(record["error"], file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
