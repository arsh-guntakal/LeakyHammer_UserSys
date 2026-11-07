"""Table and bar chart of a finished slowdown batch.

One group of bars per benchmark plus a geometric mean, one bar per memory-system
configuration, each the simulated time to commit the same instructions divided
by the baseline's. Example:

    python -m leakyhammer.experiments.spec_slowdown.plot --config default
"""

import argparse
import csv
import math
import sys
from typing import Any, Dict, List, Optional, Sequence

import matplotlib

# Headless-safe; must be selected before pyplot is first imported.
matplotlib.use("Agg")

import matplotlib.pyplot as plt

from leakyhammer import results
from leakyhammer.experiments.spec_slowdown.main import (
    BASELINE,
    EXPERIMENT,
    SlowdownConfig,
    load_config,
    trial_name,
)

FIGURE_FILE = "figure.pdf"
"""Name of the figure written in the batch directory."""

PNG_FILE = "figure.png"
"""The same figure as an image, for slides."""

TABLE_FILE = "slowdown.csv"
"""Name of the table written in the batch directory."""

MEAN = "geomean"
"""Name of the group summarizing every benchmark."""


def slowdowns(
    config: SlowdownConfig, records: Dict[str, Dict[str, Any]]
) -> Dict[str, Dict[str, float]]:
    """Returns slowdown[benchmark or MEAN][defense], baseline included (1.0).

    "records" maps trial names to stored records. A benchmark with any failed
    or missing trial is left out whole, since a partial group would compare
    different sets of runs; the caller reports which.
    """
    table: Dict[str, Dict[str, float]] = {}
    for benchmark in config.benchmarks:
        found = [
            records.get(trial_name(benchmark.name, d)) for d in config.defenses
        ]
        if any(r is None or r["status"] != "ok" for r in found):
            continue
        seconds = {d: r["sim_seconds"] for d, r in zip(config.defenses, found)}
        table[benchmark.name] = {
            d: seconds[d] / seconds[BASELINE] for d in config.defenses
        }
    if table:
        table[MEAN] = {
            d: math.exp(
                sum(math.log(row[d]) for row in table.values()) / len(table)
            )
            for d in config.defenses
        }
    return table


def plot_slowdown(
    table: Dict[str, Dict[str, float]],
    defenses: Sequence[str],
    out_path: str,
    max_insts: int,
) -> None:
    """Draws the grouped bars; the value axis starts just under the lowest."""
    groups = list(table)
    width = 0.8 / len(defenses)
    fig, ax = plt.subplots(figsize=(max(8, 1.6 * len(groups)), 4.5))
    for i, defense in enumerate(defenses):
        xs = [
            g + (i - (len(defenses) - 1) / 2) * width
            for g in range(len(groups))
        ]
        ys = [table[g][defense] for g in groups]
        bars = ax.bar(
            xs, ys, width, label=defense, edgecolor="black", linewidth=0.5
        )
        for bar, y in zip(bars, ys):
            ax.annotate(
                f"{y:.3f}",
                (bar.get_x() + bar.get_width() / 2, y),
                ha="center",
                va="bottom",
                fontsize=5,
                rotation=90,
            )
    lowest = min(v for row in table.values() for v in row.values())
    ax.set_ylim(min(0.98, math.floor(lowest * 100) / 100 - 0.01), None)
    ax.axhline(1.0, color="black", linewidth=0.8, linestyle="--")
    ax.set_xticks(range(len(groups)))
    ax.set_xticklabels(groups, fontsize=9)
    ax.set_ylabel("slowdown vs. no defense (simulated time)")
    ax.set_title(
        f"First {max_insts / 1e6:g}M instructions of each benchmark "
        "(value axis does not start at zero)",
        fontsize=9,
    )
    ax.legend(ncol=len(defenses), fontsize=8, loc="upper left")
    fig.tight_layout()
    fig.savefig(out_path)
    plt.close(fig)


def write_table(table: Dict[str, Dict[str, float]], path: str) -> None:
    """Writes the slowdowns as a CSV with one row per group."""
    defenses = list(next(iter(table.values())))
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["benchmark", *defenses])
        for group, row in table.items():
            writer.writerow([group, *(f"{row[d]:.5f}" for d in defenses)])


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
    records: Dict[str, Dict[str, Any]] = {}
    for benchmark in config.benchmarks:
        for defense in config.defenses:
            name = trial_name(benchmark.name, defense)
            record = results.load_record(batch / name)
            if record is not None:
                records[name] = record
    table = slowdowns(config, records)
    skipped: List[str] = [
        b.name for b in config.benchmarks if b.name not in table
    ]
    for name in skipped:
        print(f"{name}: left out, a trial failed or is missing")
    if not table:
        print("nothing to plot", file=sys.stderr)
        return 1
    print(f"{'':>14}" + "".join(f"{d:>18}" for d in config.defenses))
    for group, row in table.items():
        print(
            f"{group:>14}"
            + "".join(f"{row[d]:>18.4f}" for d in config.defenses)
        )
    for name in (FIGURE_FILE, PNG_FILE):
        plot_slowdown(
            table, config.defenses, str(batch / name), config.max_insts
        )
    write_table(table, str(batch / TABLE_FILE))
    print(f"wrote {batch / FIGURE_FILE}, {batch / PNG_FILE} and {TABLE_FILE}")
    return 1 if skipped else 0


if __name__ == "__main__":
    sys.exit(main())
