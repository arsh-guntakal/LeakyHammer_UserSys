"""Draws a latency probe's accesses, idle against hammered, for each defense.

One subplot per (defense, case), the same axes throughout, so a defense whose
mitigation does not depend on the hammering looks the same in both. Also writes
a table of what each trace holds. Example:

    python -m leakyhammer.experiments.idle_vs_hammered.plot --config default
"""

import argparse
import statistics
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import matplotlib

# Headless-safe; must be selected before pyplot is first imported.
matplotlib.use("Agg")

import matplotlib.pyplot as plt
import pandas as pd

from leakyhammer import results
from leakyhammer.experiments.fidelity.plot import TIMELINE_RC
from leakyhammer.experiments.idle_vs_hammered.main import (
    EXPERIMENT,
    OVERLAP,
    Case,
    ProbeConfig,
    load_config,
    trial_name,
)

SLOW_NS = 300
"""Latency above which an access counts as stalled: a normal access takes
about 130 ns, and the shortest stall (a periodic RFM) adds 350 ns."""

MITIGATION_COUNTERS = (
    "dream_r_num_drfm",
    "dream_num_mitigation",
    "rss_num_swaps",
    "srs_num_swaps",
)
"""Counters of the defenses that mitigate on demand (DRFM rounds, swaps)."""


def load_records(config: ProbeConfig, batch: Path) -> Dict[str, Dict[str, Any]]:
    """Returns the record of each trial, by name.

    Raises "FileNotFoundError" for a trial that was never run and
    "RuntimeError" for one that failed: nothing is drawn from a failure.
    """
    records = {}
    for case in config.defenses:
        for kind in case.kinds:
            name = trial_name(case.name, kind)
            record = results.load_record(batch / name)
            if record is None:
                raise FileNotFoundError(f"{name}: not run; run.py first")
            if record["status"] != "ok":
                raise RuntimeError(f"{name} failed: {record['error']}")
            records[name] = record
    return records


def summary_table(
    config: ProbeConfig, records: Dict[str, Dict[str, Any]]
) -> pd.DataFrame:
    """Returns one row per trace: its typical and slow accesses and counters."""
    rows = []
    for case in config.defenses:
        for kind in case.kinds:
            record = records[trial_name(case.name, kind)]
            latencies: List[int] = record["latencies"]
            slow = [v for v in latencies if v > SLOW_NS]
            counters = record["counters"]
            rows.append(
                {
                    "defense": case.label,
                    "case": kind,
                    "median_ns": statistics.median(latencies),
                    "slow_accesses": len(slow),
                    "longest_ns": max(latencies),
                    "alerts": counters.get("prac_num_recovery", 0),
                    "periodic_rfms": counters.get("tprac_num_tb_rfm", 0),
                    "mitigations": sum(
                        counters.get(name, 0) for name in MITIGATION_COUNTERS
                    ),
                }
            )
    return pd.DataFrame(rows)


def _kind_label(case: Case, kind: str) -> str:
    """Returns how a panel names its situation, e.g. "hammered, overlap"."""
    if kind == "idle" or not case.overlap:
        return kind
    return "hammered, overlap" if kind == OVERLAP else "hammered, disjoint"


def plot_traces(
    config: ProbeConfig,
    records: Dict[str, Dict[str, Any]],
    out_path: Path,
) -> None:
    """Draws every trace as latency against access index, one subplot each."""
    top = max(max(r["latencies"]) for r in records.values())
    step = 2000 if top < 5000 else 4000
    panels_total = sum(len(c.kinds) for c in config.defenses)
    height = config.panel_inches * panels_total + 0.6
    with plt.rc_context(TIMELINE_RC):
        fig, axes = plt.subplots(
            panels_total,
            1,
            figsize=(3.8, height),
            sharex=True,
            sharey=True,
        )
        panels = iter(axes)
        for case in config.defenses:
            for kind in case.kinds:
                ax = next(panels)
                latencies = records[trial_name(case.name, kind)]["latencies"]
                ax.plot(latencies, color="#1f3a5f", linewidth=0.5)
                ax.set_xlim(0, len(latencies))
                # Ticks outside the current view autoscale that axis alone;
                # setting the limit last, on every panel, keeps a shared y
                # axis (sharey) from drifting apart panel to panel.
                ax.set_yticks([0, step, 2 * step])
                ax.set_ylim(0, top * 1.35)
                for side in ("top", "right"):
                    ax.spines[side].set_visible(False)
                ax.tick_params(width=0.6, length=2.5)
                ax.text(
                    0.012,
                    0.97,
                    f"{case.label} ({_kind_label(case, kind)})",
                    transform=ax.transAxes,
                    va="top",
                )
        axes[-1].set_xlabel("Memory access index")
        fig.text(0.015, 0.5, "Access latency (ns)", rotation=90, va="center")
        fig.subplots_adjust(
            left=0.17, right=0.94, top=0.99, bottom=0.45 / height
        )
        fig.savefig(out_path)
        plt.close(fig)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Command-line entry point; returns the process exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--config", required=True, help="config name or YAML path"
    )
    parser.add_argument("--batch", default=None)
    args = parser.parse_args(argv)

    config = load_config(args.config)
    batch = results.batch_dir(EXPERIMENT, args.batch or config.name)
    records = load_records(config, batch)
    out = batch / "analysis"
    out.mkdir(parents=True, exist_ok=True)
    table = summary_table(config, records)
    table.to_csv(out / "summary.csv", index=False)
    print(table.to_string(index=False))
    plot_traces(config, records, out / f"{config.figure}-idle-vs-hammered.pdf")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
