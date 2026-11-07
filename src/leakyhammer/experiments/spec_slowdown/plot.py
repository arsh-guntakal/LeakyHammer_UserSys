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
import matplotlib.patches

# Headless-safe; must be selected before pyplot is first imported.
matplotlib.use("Agg")

import matplotlib.pyplot as plt

from leakyhammer import results
from leakyhammer.experiments.spec_slowdown.main import (
    EXPERIMENT,
    SlowdownConfig,
    load_config,
    split_threshold,
    trial_name,
)

FIGURE_FILE = "figure_{config}.pdf"
"""Name of the figure written in the batch directory, per config, so two
configs that share a batch do not overwrite each other."""

PNG_FILE = "figure_{config}.png"
"""The same figure as an image, for slides."""

TABLE_FILE = "slowdown_{config}.csv"
"""Name of the table written in the batch directory."""

MEAN = "geomean"
"""Name of the group summarizing every benchmark."""

LABELS = {
    "baseline": "Baseline",
    "baseline_allbank": "Baseline",
    "prac": "PRAC",
    "rfm": "RFM",
    "dream": "DREAM-C",
    "dream_r": "DREAM-R",
    "rrs": "RRS",
    "tprac": "TPRAC",
}
"""Legend names; a configuration not listed is shown as it is written."""

DOUBLE_COLUMN_INCHES = 7.16
"""Width of a double-column figure in a two-column paper."""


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
            d: seconds[d] / seconds[config.reference] for d in config.defenses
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


def plot_overview(
    table: Dict[str, Dict[str, float]],
    config: SlowdownConfig,
    out_path: str,
) -> None:
    """Draws every benchmark at double-column width, placeholders included.

    A bar is solid only where it was measured. The reference of a measured
    benchmark is 1.0, and every unmeasured bar (a defense not run yet, or a
    benchmark with no runs) is a hatched placeholder at 1.0 that says nothing
    about its value. The last group is the geometric mean over the measured
    benchmarks, per technique.
    """
    series = [config.reference]
    series += [d for d in config.defenses if d != config.reference]
    series += [d for d in config.planned if d not in series]
    groups = [b.name for b in config.benchmarks] + [MEAN]
    width = 0.8 / len(series)
    fig, ax = plt.subplots(figsize=(DOUBLE_COLUMN_INCHES, 2.6))
    ax.axvline(len(groups) - 1.5, color="0.5", linewidth=0.5)
    colors = plt.get_cmap("tab10")
    for i, name in enumerate(series):
        offset = (i - (len(series) - 1) / 2) * width
        for g, group in enumerate(groups):
            measured = group in table and name in table[group]
            ax.bar(
                g + offset,
                table[group][name] if measured else 1.0,
                width,
                color=colors(i) if measured else "white",
                edgecolor="black" if measured else "0.6",
                linewidth=0.3,
                hatch=None if measured else "////",
            )
    handles = [
        matplotlib.patches.Patch(
            facecolor=colors(i), edgecolor="black", linewidth=0.3
        )
        for i in range(len(series))
    ]
    handles.append(
        matplotlib.patches.Patch(
            facecolor="white", edgecolor="0.6", hatch="////", linewidth=0.3
        )
    )
    labels = [LABELS.get(n, n) for n in series] + ["not measured yet"]
    ax.legend(
        handles,
        labels,
        ncol=len(labels),
        fontsize=6,
        loc="lower center",
        bbox_to_anchor=(0.5, 1.0),
        frameon=False,
    )
    # The axis is truncated: a bar is the slowdown above the bottom edge, so
    # the reference and the placeholders (both 1.0x) are short stubs.
    measured_max = max(
        (v for row in table.values() for v in row.values()), default=1.0
    )
    ax.set_ylim(0.9, max(1.15, measured_max * 1.03))
    ax.axhline(1.0, color="black", linewidth=0.5, linestyle="--")
    ax.set_xlim(-0.6, len(groups) - 0.4)
    ax.set_xticks(range(len(groups)))
    ax.set_xticklabels(
        [g if g == MEAN else g.rsplit("_", 1)[0] for g in groups],
        rotation=90,
        fontsize=6,
    )
    ax.tick_params(axis="y", labelsize=6)
    ax.set_ylabel("Slowdown (simulated time)", fontsize=7)
    fig.tight_layout(pad=0.3)
    fig.savefig(out_path)
    plt.close(fig)


DRFMAB_SECONDS = 280e-9
"""Time a DREAM-C mitigation blocks its rank (DDR5-VRR: 2 x BRC x 70 ns)."""


def blocked_percent(
    config: SlowdownConfig,
    records: Dict[str, Dict[str, Any]],
    benchmarks: Sequence[str],
) -> Dict[str, float]:
    """Returns, per configuration, the percent of run time DRAM is blocked.

    A mitigation stalls the rank for "DRFMAB_SECONDS"; the percentage is that
    time over the run's simulated time, averaged over "benchmarks". It is the
    cost a technique charges the memory system before the program's ability
    to hide it, so techniques with different mitigations compare on it.
    """
    blocked: Dict[str, float] = {}
    for defense in config.defenses:
        if split_threshold(defense)[1] is None:
            continue
        shares = []
        for b in benchmarks:
            record = records[trial_name(b, defense)]
            stall = record["mitigations"] * DRFMAB_SECONDS
            shares.append(100 * stall / record["sim_seconds"])
        blocked[defense] = sum(shares) / len(shares)
    return blocked


def plot_threshold(
    table: Dict[str, Dict[str, float]],
    config: SlowdownConfig,
    blocked: Dict[str, float],
    out_path: str,
) -> None:
    """Draws two panels against T_RH, one line per technique.

    (a) is the geometric-mean slowdown, with a dashed line for the baseline
    (1.0x) that a threshold approaching infinity should approach. (b) is the
    percent of run time DRAM is blocked by mitigations, averaged over the
    benchmarks.
    """
    lines: Dict[str, List[Any]] = {}
    counts: Dict[str, List[Any]] = {}
    dummies: Dict[str, List[Any]] = {}
    for defense in config.defenses:
        base, trh = split_threshold(defense)
        if trh is not None:
            lines.setdefault(base, []).append((trh, table[MEAN][defense]))
            counts.setdefault(base, []).append((trh, blocked[defense]))
    for defense in config.planned:
        base, trh = split_threshold(defense)
        if trh is not None:
            dummies.setdefault(base, []).append((trh, 1.0))
    fig, (ax, bx) = plt.subplots(2, 1, figsize=(3.4, 3.0), sharex=True)
    ax.axhline(
        1.0, color="black", linewidth=0.8, linestyle="--", label="Baseline"
    )
    for base, points in lines.items():
        points.sort()
        (line,) = ax.plot(
            [p[0] for p in points],
            [p[1] for p in points],
            marker="o",
            markersize=3,
            linewidth=1,
            label=LABELS.get(base, base),
        )
        # Placeholders continue the line, hollow and dashed: not measured.
        extra = sorted(dummies.get(base, []))
        if extra:
            ax.plot(
                [points[-1][0]] + [p[0] for p in extra],
                [points[-1][1]] + [p[1] for p in extra],
                marker="o",
                markersize=3,
                markerfacecolor="white",
                linewidth=1,
                linestyle=":",
                color=line.get_color(),
            )
        bx.plot(
            *zip(*sorted(counts[base])),
            marker="o",
            markersize=3,
            linewidth=1,
            color=line.get_color(),
        )
    shown = list(lines.values()) + list(dummies.values())
    thresholds = sorted({p[0] for pts in shown for p in pts})
    bx.set_xscale("log", basex=2)
    bx.set_xticks(thresholds)
    bx.set_xticklabels([str(t) for t in thresholds], fontsize=6)
    bx.minorticks_off()
    for panel in (ax, bx):
        panel.tick_params(axis="y", labelsize=6)
    bx.set_xlabel("RowHammer threshold $T_{RH}$", fontsize=7)
    ax.set_ylabel("Geomean slowdown", fontsize=7)
    bx.set_ylabel("DRAM blocked (% of time)", fontsize=7)
    ax.set_title("(a)", fontsize=7, loc="left", pad=2)
    bx.set_title("(b)", fontsize=7, loc="left", pad=2)
    handles, labels = ax.get_legend_handles_labels()
    if dummies:
        ax.plot(
            [], [], "o:", color="0.4", markerfacecolor="white", markersize=3
        )
        handles = [*handles, ax.lines[-1]]
        labels = [*labels, "not measured yet (dummy 1.0)"]
    ax.legend(handles, labels, fontsize=6, frameon=False)
    fig.tight_layout(pad=0.3)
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
        note = "placeholder" if config.figure == "overview" else "left out"
        print(f"{name}: {note}, a trial failed or is missing")
    if not table:
        print("nothing to plot", file=sys.stderr)
        return 1
    print(f"{'':>14}" + "".join(f"{d:>18}" for d in config.defenses))
    for group, row in table.items():
        print(
            f"{group:>14}"
            + "".join(f"{row[d]:>18.4f}" for d in config.defenses)
        )
    names = [f.format(config=config.name) for f in (FIGURE_FILE, PNG_FILE)]
    table_name = TABLE_FILE.format(config=config.name)
    for name in names:
        if config.figure == "threshold":
            blocked = blocked_percent(
                config, records, [g for g in table if g != MEAN]
            )
            plot_threshold(table, config, blocked, str(batch / name))
        elif config.figure == "overview":
            plot_overview(table, config, str(batch / name))
        else:
            plot_slowdown(
                table, config.defenses, str(batch / name), config.max_insts
            )
    write_table(table, str(batch / table_name))
    print(f"wrote {batch / names[0]}, {names[1]} and {table_name}")
    # The overview is meant to have placeholders; the other figure is not.
    return 1 if skipped and config.figure == "grouped" else 0


if __name__ == "__main__":
    sys.exit(main())
