"""Figures and tables for a finished fidelity sweep.

Draws two figures per defense: the stress hammer (the most activations
any row received unmitigated, with the defense off and on, against the bound
the defense promises) and the protocol replay (a back-off against the
specified timeline, with a table of every property checked).

Example:
    python -m leakyhammer.experiments.fidelity.plot --config prac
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
from matplotlib.axes import Axes

from leakyhammer import results
from leakyhammer.experiments.fidelity.main import (
    ABO_ACT_NS,
    EXPERIMENT,
    PROTOCOL_TRIAL,
    RECOVERY_RFMS,
    TIMELINE_TRIAL,
    VARIANTS,
    FidelityConfig,
    hammer_trial_name,
    load_config,
)
from leakyhammer.experiments.fidelity.main import (
    trial_names as fidelity_trial_names,
)

STYLE = {
    "off": {"color": "#9a9a9a", "label": "Defense off"},
    "on": {"color": "#2a6fb0", "label": "Defense on"},
    "bound": {"color": "black", "linestyle": "--", "linewidth": 1.5},
    "spec": {"color": "#d9822b"},
    "counter": {"color": "#2a6fb0", "linewidth": 1.2},
    "alert": {"color": "#c0392b", "linewidth": 1.4},
    "refresh": {"color": "#2e8b57", "linewidth": 1.4, "linestyle": "--"},
    "stall": {"color": "#808080", "alpha": 0.5},
    "measured": {"color": "#2a6fb0"},
    "pass": "#2e8b57",
    "fail": "#c0392b",
    "font_size": 11,
}
"""One look for every defense's figures, so the appendix reads as a set."""


def load_records(
    config: FidelityConfig, batch: Path
) -> Dict[str, Dict[str, Any]]:
    """Returns the record of each trial of "config", by trial name.

    Raises "FileNotFoundError" for a trial that was never run and
    "RuntimeError" for one that failed: nothing is averaged over a failure.
    """
    records = {}
    names = fidelity_trial_names(config)
    for name in names:
        record = results.load_record(batch / name)
        if record is None:
            raise FileNotFoundError(f"{batch / name}: no result; run it first")
        if record["status"] != "ok":
            raise RuntimeError(f"{name} failed: {record['error']}")
        records[name] = record
    return records


def hammer_table(
    config: FidelityConfig, records: Dict[str, Dict[str, Any]]
) -> pd.DataFrame:
    """Returns the peak per hammered-row count, defense off and on."""
    rows = []
    for count in config.rows:
        row = {"rows": count}
        for variant in VARIANTS:
            row[variant] = records[hammer_trial_name(variant, count)]["peak"]
        rows.append(row)
    return pd.DataFrame(rows, columns=["rows", *VARIANTS])


def plot_hammer(
    config: FidelityConfig, table: pd.DataFrame, out_path: Path
) -> None:
    """Draws the most activations a row got unmitigated, off against on."""
    plt.rcParams.update({"font.size": STYLE["font_size"]})
    fig, ax = plt.subplots(figsize=(6.5, 3.4))
    width = 0.38
    xs = range(len(table))
    for shift, variant in ((-width / 2, "off"), (width / 2, "on")):
        ax.bar(
            [x + shift for x in xs],
            table[variant],
            width,
            color=STYLE[variant]["color"],
            label=STYLE[variant]["label"],
        )
        for x, value in zip(xs, table[variant]):
            ax.text(
                x + shift,
                value * 1.1,
                f"{value:,}",
                ha="center",
                va="bottom",
                fontsize=8,
            )
    ax.axhline(
        config.bound,
        label=f"Bound ({config.bound})",
        **{k: v for k, v in STYLE["bound"].items()},
    )
    ax.set_yscale("log")
    ax.set_xticks(list(xs))
    ax.set_xticklabels([str(r) for r in table["rows"]])
    ax.set_xlabel("Rows hammered per thread (two threads, one bank)")
    ax.set_ylabel("Most activations of one row\nsince its last mitigation")
    ax.set_ylim(1, table[["off", "on"]].to_numpy().max() * 4)
    ax.legend(frameon=False, fontsize=9, loc="upper right", ncol=3)
    ax.set_title(
        f"{config.defense.upper()}: stress hammer, "
        f"{config.accesses:,} accesses per thread",
        fontsize=STYLE["font_size"],
    )
    fig.tight_layout()
    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)


def _track(
    ax: Axes,
    y: float,
    segments: Sequence[Dict[str, Any]],
    color: str,
) -> None:
    """Draws one timeline row: boxes of (start, length, label) in ns."""
    for seg in segments:
        ax.barh(
            y,
            seg["length"],
            left=seg["start"],
            height=0.5,
            color=color,
            alpha=seg.get("alpha", 0.85),
            edgecolor="white",
            hatch=seg.get("hatch"),
        )
        ax.text(
            seg["start"] + seg["length"] / 2,
            y,
            seg["label"],
            ha="center",
            va="center",
            fontsize=8,
            color="white" if seg.get("alpha", 1) > 0.5 else "black",
        )


def plot_protocol(
    config: FidelityConfig, record: Dict[str, Any], out_path: Path
) -> None:
    """Draws one back-off against the specified one, and the check table."""
    plt.rcParams.update({"font.size": STYLE["font_size"]})
    tck = record["tck_ns"]
    rfm_ns = record["timings"]["nRFM1"] * tck
    episode = record["episodes"][0]
    window = (episode["recovery_clk"] - episode["assert_clk"]) * tck
    recovery = (episode["delay_clk"] - episode["recovery_clk"]) * tck + rfm_ns
    delay = (episode["normal_clk"] - episode["delay_clk"]) * tck - rfm_ns
    span = ABO_ACT_NS + RECOVERY_RFMS * rfm_ns

    fig = plt.figure(figsize=(8, 5.4))
    grid = fig.add_gridspec(2, 1, height_ratios=[1, 1.5], hspace=0.45)
    ax = fig.add_subplot(grid[0])
    spec = [{"start": 0, "length": ABO_ACT_NS, "label": ""}] + [
        {
            "start": ABO_ACT_NS + i * rfm_ns,
            "length": rfm_ns,
            "label": "RFMab",
        }
        for i in range(RECOVERY_RFMS)
    ]
    measured = [
        {"start": 0, "length": window, "label": ""},
        {
            "start": window,
            "length": recovery,
            "label": f"recovery, {RECOVERY_RFMS} RFMab per rank "
            f"({recovery:,.0f} ns)",
        },
        {
            "start": window + recovery,
            "length": span * 0.12,
            "label": "delay",
            "alpha": 0.25,
            "hatch": "//",
        },
    ]
    _track(ax, 1, spec, STYLE["spec"]["color"])
    _track(ax, 0, measured, STYLE["measured"]["color"])
    ax.annotate(
        f"{ABO_ACT_NS} ns",
        (window / 2, 0.3),
        xytext=(window / 2 + span * 0.04, -0.62),
        fontsize=8,
        ha="left",
        arrowprops={"arrowstyle": "-", "linewidth": 0.6},
    )
    ax.text(
        window + recovery + span * 0.14,
        0,
        f"then {RECOVERY_RFMS} activations\n({delay / 1000:.1f} us here)",
        va="center",
        fontsize=8,
    )
    ax.set_xlim(-span * 0.01, span * 1.25)
    ax.set_ylim(-0.9, 1.5)
    ax.set_yticks([0, 1])
    ax.set_yticklabels(
        [f"Measured\n(back-off 1 of {len(record['episodes'])})", "Specified"]
    )
    ax.tick_params(axis="y", length=0)
    ax.set_xlabel("Time after the alert (ns)")
    ax.set_title(
        f"{config.defense.upper()}: one back-off, specified and measured",
        fontsize=STYLE["font_size"],
    )
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)

    table_ax = fig.add_subplot(grid[1])
    table_ax.axis("off")
    cells = [
        [c["property"], c["spec"], c["measured"], f"{c['passed']}/{c['total']}"]
        for c in record["checks"]
    ]
    table = table_ax.table(
        cellText=cells,
        colLabels=["Property", "Specified", "Measured", "Held"],
        colWidths=[0.40, 0.25, 0.25, 0.10],
        loc="upper center",
        cellLoc="left",
    )
    table.auto_set_font_size(False)
    table.set_fontsize(8)
    table.scale(1, 1.35)
    for i, check in enumerate(record["checks"], start=1):
        ok = check["passed"] == check["total"]
        table[(i, 3)].get_text().set_color(STYLE["pass" if ok else "fail"])
    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)


def _counter_steps(
    events: Sequence[Sequence[int]], row: int
) -> Tuple[List[int], List[int]]:
    """Returns the clocks and values of one row's counter, step by step.

    An activation sets the counter to its logged value; a mitigation resets it
    to zero.
    """
    clocks: List[int] = []
    values: List[int] = []
    for kind, event_row, count, clk in events:
        if event_row != row:
            continue
        clocks.append(clk)
        values.append(0 if kind == "RFM" else count)
    return clocks, values


def plot_timeline(
    config: FidelityConfig, record: Dict[str, Any], out_path: Path
) -> None:
    """Draws each hammered row's counter against the alerts and the stalls.

    One subplot per row, top to bottom in the order the recovery reset them.
    A red line marks an alert, a dashed green line a mitigation that refreshed
    the row (and reset its counter), and a grey band the time the bank was
    stalled for the recovery.
    """
    plt.rcParams.update({"font.size": STYLE["font_size"]})
    tck_us = record["tck_ns"] / 1000
    rfm_clk = record["timings"]["nRFM1"]
    episodes = record["episodes"]
    stalls = [(e["recovery_clk"], e["delay_clk"] + rfm_clk) for e in episodes]
    origin = min(clk for _, _, _, clk in record["events"])
    # Show only a little before the first alert and after the last back-off:
    # the counters' climb to the threshold takes hundreds of microseconds and
    # would squeeze the events into a line.
    margin = 6 / tck_us
    shown = (
        episodes[0]["assert_clk"] - margin,
        episodes[-1]["normal_clk"] + margin,
    )

    def us(clk: float) -> float:
        """Returns a clock as microseconds since the first activation."""
        return (clk - origin) * tck_us

    def first_reset(row: int) -> int:
        """Returns the clock of the first mitigation that reset a row."""
        return min(
            clk
            for kind, r, count, clk in record["events"]
            if kind == "RFM" and r == row and count > 0
        )

    rows = sorted(record["rows"], key=first_reset)
    fig, axes = plt.subplots(
        len(rows), 1, figsize=(7.2, 1.15 * len(rows) + 1.2), sharex=True
    )
    for ax, row in zip(axes, rows):
        clocks, values = _counter_steps(record["events"], row)
        ax.step(
            [us(x) for x in clocks],
            values,
            where="post",
            label="Row counter",
            **STYLE["counter"],
        )
        ax.axhline(config.threshold, color="black", linestyle=":", linewidth=1)
        for start, end in stalls:
            ax.axvspan(
                us(start),
                us(end),
                label="Bank stalled",
                facecolor=STYLE["stall"]["color"],
                edgecolor=STYLE["stall"]["color"],
                alpha=STYLE["stall"]["alpha"],
                linewidth=0.8,
            )
        for episode in episodes:
            ax.axvline(
                us(episode["assert_clk"]),
                label="Alert raised",
                **STYLE["alert"],
            )
        for kind, r, count, clk in record["events"]:
            if kind == "RFM" and r == row and count > 0:
                ax.axvline(us(clk), label="Row refreshed", **STYLE["refresh"])
        ax.set_xlim(us(shown[0]), us(shown[1]))
        ax.set_ylim(0, config.threshold * 1.25)
        ax.text(0.01, 0.55, f"Row {row}", transform=ax.transAxes, fontsize=8)
        ax.set_yticks([0, config.threshold])
    axes[0].set_title(
        f"{config.defense.upper()}: five rows hammered two apart, "
        f"N_BO = {config.threshold}",
        fontsize=STYLE["font_size"],
    )
    fig.text(
        0.0,
        0.55,
        "Counter value",
        rotation=90,
        va="center",
        fontsize=STYLE["font_size"],
    )
    axes[-1].set_xlabel("Time since the first activation (us)")
    handles: Dict[str, Any] = {}
    for ax in axes:
        for handle, label in zip(*ax.get_legend_handles_labels()):
            handles.setdefault(label, handle)
    fig.legend(
        list(handles.values()),
        list(handles),
        loc="lower center",
        ncol=len(handles),
        frameon=False,
        fontsize=9,
    )
    fig.tight_layout(rect=(0, 0.05, 1, 1))
    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Command-line entry point; returns the process exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--config", required=True, help="config name or YAML path"
    )
    parser.add_argument(
        "--batch", default=None, help="batch name (default: config name)"
    )
    args = parser.parse_args(argv)

    config = load_config(args.config)
    batch = results.batch_dir(EXPERIMENT, args.batch or config.name)
    records = load_records(config, batch)
    out = batch / "analysis"
    out.mkdir(parents=True, exist_ok=True)

    table = hammer_table(config, records)
    table.to_csv(out / "hammer.csv", index=False)
    plot_hammer(config, table, out / "hammer.pdf")
    protocol = records[PROTOCOL_TRIAL]
    pd.DataFrame(protocol["checks"]).to_csv(out / "protocol.csv", index=False)
    plot_protocol(config, protocol, out / "protocol.pdf")
    plot_timeline(config, records[TIMELINE_TRIAL], out / "timeline.pdf")

    print(table.to_string(index=False))
    print(f"bound: {config.bound}")
    for check in protocol["checks"]:
        print(
            f"{check['property']}: {check['passed']}/{check['total']} "
            f"({check['measured']}; specified {check['spec']})"
        )
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
