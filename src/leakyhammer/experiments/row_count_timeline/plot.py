"""Draws the highest per-row activation count over time, one subplot per run.

The first subplot is an ordinary program and the others are hammers of an
increasing number of rows; every subplot shares the count axis. Example:

    python -m leakyhammer.experiments.row_count_timeline.plot --config dream_r
"""

import argparse
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import matplotlib

# Headless-safe; must be selected before pyplot is first imported.
matplotlib.use("Agg")

import matplotlib.pyplot as plt
import pandas as pd

from leakyhammer import results
from leakyhammer.experiments.fidelity.plot import TIMELINE_RC
from leakyhammer.experiments.row_count_timeline.main import (
    EXPERIMENT,
    TimelineConfig,
    hammer_trial_name,
    load_config,
    spec_trial_name,
    trial_names,
)


def load_records(
    config: TimelineConfig, batch: Path
) -> Dict[str, Dict[str, Any]]:
    """Returns the record of each trial, by name.

    Raises "FileNotFoundError" for a trial that was never run and
    "RuntimeError" for one that failed: nothing is drawn from a failure.
    """
    records = {}
    for name in trial_names(config):
        record = results.load_record(batch / name)
        if record is None:
            raise FileNotFoundError(f"{name}: not run; run.py first")
        if record["status"] != "ok":
            raise RuntimeError(f"{name} failed: {record['error']}")
        records[name] = record
    return records


def series_ms(record: Dict[str, Any]) -> Tuple[List[float], List[int]]:
    """Returns (milliseconds since the first activation, highest count).

    The count of each sample is the highest any row reached since the
    previous one, so a spike between two samples is not missed.
    """
    peaks: List[int] = record["peak"]
    first = next((i for i, p in enumerate(peaks) if p > 0), 0)
    origin = record["clocks"][first]
    times = [
        (c - origin) * record["tck_ns"] / 1e6 for c in record["clocks"][first:]
    ]
    return times, peaks[first:]


def panel_label(config: TimelineConfig, name: str) -> str:
    """Returns the text a subplot is labelled with."""
    if name == spec_trial_name(config):
        return f"{config.benchmark.rsplit('_', 1)[0]} (SPEC)"
    rows = next(r for r in config.rows if hammer_trial_name(r) == name)
    return f"RowHammer stressor ({rows} row{'s' if rows != 1 else ''})"


def summary_table(
    config: TimelineConfig, records: Dict[str, Dict[str, Any]]
) -> pd.DataFrame:
    """Returns each run's highest count and how long it was traced."""
    rows = []
    for name in trial_names(config):
        times, peaks = series_ms(records[name])
        rows.append(
            {
                "run": panel_label(config, name),
                "highest_count": max(peaks),
                "traced_ms": round(times[-1], 3),
            }
        )
    return pd.DataFrame(rows)


def plot_timelines(
    config: TimelineConfig,
    records: Dict[str, Dict[str, Any]],
    out_path: Path,
) -> None:
    """Draws every run's highest count against time, one subplot each.

    The subplots share both axes, in the look of the other timeline figures.
    The time axis stops where the shortest run does, so no subplot ends before
    the right edge.
    """
    names = trial_names(config)
    series = {name: series_ms(records[name]) for name in names}
    end = min(times[-1] for times, _ in series.values())
    top = max(
        max(p for t, p in zip(*series[name]) if t <= end) for name in names
    )
    with plt.rc_context(TIMELINE_RC):
        fig, axes = plt.subplots(
            len(names),
            1,
            figsize=(3.5, 0.63 * len(names) + 0.9),
            sharex=True,
            sharey=True,
        )
        for ax, name in zip(axes, names):
            times, peaks = series[name]
            ax.plot(times, peaks, color="#1f3a5f", linewidth=1.0)
            ax.set_xlim(0, end)
            ax.set_ylim(0, top * 1.4)
            for side in ("top", "right"):
                ax.spines[side].set_visible(False)
            ax.tick_params(width=0.6, length=2.5)
            ax.text(
                0.012,
                0.94,
                panel_label(config, name),
                transform=ax.transAxes,
                va="top",
            )
        axes[-1].set_xlabel("Time since the first activation (ms)")
        fig.suptitle(
            f"{config.label} Timeline",
            fontsize=10,
            y=0.995,
        )
        fig.text(
            0.02,
            0.5,
            "Highest activation count of any row",
            rotation=90,
            va="center",
        )
        fig.subplots_adjust(left=0.17, right=0.98, top=0.93, bottom=0.14)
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
    plot_timelines(
        config,
        records,
        out / f"{config.label.lower().replace('-', '_')}-row-counts.pdf",
    )
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
