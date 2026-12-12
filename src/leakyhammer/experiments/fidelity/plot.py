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
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import matplotlib
import matplotlib.patches

# Headless-safe; must be selected before pyplot is first imported.
matplotlib.use("Agg")

import matplotlib.pyplot as plt
import numpy as np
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


TIMELINE_RC = {
    "font.family": "serif",
    "font.serif": ["STIXGeneral"],
    "mathtext.fontset": "stix",
    "font.size": 8,
    "axes.linewidth": 0.6,
    "pdf.fonttype": 42,
}
"""Matplotlib settings that give the timeline a paper's look: a Times-like
serif, thin axes and fonts that embed as text."""

ZOOM_PAD_US = 0.7
"""Microseconds the zoomed column shows before the first alert and after the
last back-off."""


def _alert_rows(record: Dict[str, Any]) -> List[int]:
    """Returns, per back-off, the row that raised the alert.

    That is the row with the highest counter when the alert was asserted; of
    rows tied at the threshold, the one that got there first.
    """
    rows = []
    for episode in record["episodes"]:
        latest: Dict[int, Tuple[int, int]] = {}
        for kind, row, count, clk in record["events"]:
            if clk < episode["assert_clk"]:
                # A mitigation leaves the row at zero.
                latest[row] = (count if kind == "ACT" else 0, clk)
        rows.append(min(latest, key=lambda r: (-latest[r][0], latest[r][1])))
    return rows


def plot_timeline(
    config: FidelityConfig, record: Dict[str, Any], out_path: Path
) -> None:
    """Draws a timeline of the kind the config's defense calls for."""
    if record["kind"] == "tb_rfm":
        plot_tb_rfm_timeline(config, record, out_path)
    else:
        plot_abo_timeline(config, record, out_path)


def plot_tb_rfm_timeline(
    config: FidelityConfig, record: Dict[str, Any], out_path: Path
) -> None:
    """Draws each hammered row's counter against the periodic RFMs.

    One subplot per hammered row, ordered by when an RFM first reset it. A grey
    band is the time the bank was stalled by an RFM; the RFMs come at fixed
    intervals whatever the counters hold, and each resets the bank's hottest
    row, so every counter climbs in a sawtooth far below the back-off
    threshold and no alert is raised.
    """
    tck_us = record["tck_ns"] / 1000
    rfm_clk = record["timings"]["nRFM1"]
    events = record["events"]
    origin = min(clk for _, _, _, clk in events)
    # Every row has a counter up to its own last event; draw only up to the
    # earliest of those, so no subplot ends before the right edge.
    end = min(
        max(clk for _, r, _, clk in events if r == row)
        for row in record["rows"]
    )

    def us(clk: float) -> float:
        """Returns a clock as microseconds since the first activation."""
        return (clk - origin) * tck_us

    resets = sorted(clk for kind, _, _, clk in events if kind == "RFM")
    rows = sorted(
        record["rows"],
        key=lambda row: min(
            clk for kind, r, _, clk in events if kind == "RFM" and r == row
        ),
    )
    ceiling = 70
    with plt.rc_context(TIMELINE_RC):
        fig, axes = plt.subplots(
            len(rows),
            1,
            figsize=(3.5, 0.63 * len(rows) + 0.9),
            sharex=True,
            sharey=True,
        )
        for ax, row in zip(axes, rows):
            clocks, values = _counter_steps(events, row)
            ax.step(
                [us(x) for x in clocks],
                values,
                where="post",
                color="#1f3a5f",
                linewidth=1.0,
            )
            for clk in resets:
                ax.axvspan(
                    us(clk),
                    us(clk + rfm_clk),
                    facecolor="#bdbdbd",
                    edgecolor="#bdbdbd",
                    linewidth=0.6,
                )
            ax.set_xlim(0, us(end))
            ax.set_ylim(0, ceiling)
            ax.set_yticks([0, 20, 40])
            for side in ("top", "right"):
                ax.spines[side].set_visible(False)
            ax.tick_params(width=0.6, length=2.5)
            ax.set_ylabel(f"Row {row}", labelpad=2)
        arrow = {"arrowstyle": "-|>", "color": "black", "linewidth": 0.7}
        label = {
            "ha": "left",
            "va": "center",
            "bbox": {"facecolor": "white", "edgecolor": "none", "pad": 0.8},
            "zorder": 6,
        }
        stall = us(resets[0])
        axes[0].annotate(
            "",
            xy=(stall + rfm_clk * tck_us / 1000 + 0.05, 55),
            xytext=(stall + 13, 55),
            arrowprops={**arrow, "shrinkA": 0, "shrinkB": 0},
        )
        axes[0].text(stall + 13.5, 55, "Bank stalled", **label)
        drop = us(
            min(c for k, r, _, c in events if k == "RFM" and r == rows[1])
        )
        axes[1].annotate(
            "Row refreshed",
            xy=(drop + 0.2, 10),
            xytext=(drop + 3, 57),
            arrowprops=arrow,
            ha="left",
            va="center",
        )
        # The heads sit on two consecutive RFMs, so the span is one window.
        left, right = us(resets[4]), us(resets[5])
        axes[-1].annotate(
            "",
            xy=(left, 64),
            xytext=(right, 64),
            arrowprops={
                **arrow,
                "arrowstyle": "<|-|>",
                "shrinkA": 0,
                "shrinkB": 0,
            },
        )
        axes[-1].text(
            (left + right) / 2,
            58,
            f"{record['window_ns']}ns",
            ha="center",
            va="top",
            bbox=label["bbox"],
            zorder=6,
        )
        axes[-1].set_xlabel("Time since the first activation (\u00b5s)")
        fig.suptitle("TPRAC Timeline", fontsize=10, y=0.995)
        fig.text(0.02, 0.5, "Counter value", rotation=90, va="center")
        fig.subplots_adjust(left=0.22, right=0.98, top=0.93, bottom=0.14)
        fig.savefig(out_path)
        plt.close(fig)


def plot_abo_timeline(
    config: FidelityConfig, record: Dict[str, Any], out_path: Path
) -> None:
    """Draws each hammered row's counter against the alerts and the stalls.

    One subplot per hammered row, ordered by when the recovery reset it, zoomed
    on the back-offs. A grey band is the time the bank was stalled for the
    recovery. A dashed red line marks an alert, drawn only on the row whose
    activation raised it; the other rows are annotated where they were
    refreshed. The figure is one column wide.
    """
    tck_us = record["tck_ns"] / 1000
    rfm_clk = record["timings"]["nRFM1"]
    episodes = record["episodes"]
    stalls = [(e["recovery_clk"], e["delay_clk"] + rfm_clk) for e in episodes]
    origin = min(clk for _, _, _, clk in record["events"])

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
    alerts = {
        row: [
            us(e["assert_clk"])
            for e, r in zip(episodes, _alert_rows(record))
            if r == row
        ]
        for row in rows
    }
    zoom = (
        us(episodes[0]["assert_clk"]) - ZOOM_PAD_US,
        us(episodes[-1]["normal_clk"]) + ZOOM_PAD_US,
    )
    stall_spans = [(us(a), us(b)) for a, b in stalls]
    ceiling = 1400
    with plt.rc_context(TIMELINE_RC):
        fig, axes = plt.subplots(
            len(rows),
            1,
            figsize=(3.5, 0.63 * len(rows) + 0.9),
            sharex=True,
            sharey=True,
        )
        for ax, row in zip(axes, rows):
            clocks, values = _counter_steps(record["events"], row)
            ax.step(
                [us(x) for x in clocks],
                values,
                where="post",
                color="#1f3a5f",
                linewidth=1.0,
            )
            for start, stop in stall_spans:
                ax.axvspan(start, stop, facecolor="#d9d9d9", edgecolor="none")
            for x in alerts[row]:
                ax.axvline(x, color="#a61e1e", linewidth=2.0, linestyle="--")
            ax.set_xlim(*zoom)
            ax.set_ylim(0, ceiling)
            ax.set_yticks([0, config.threshold])
            for side in ("top", "right"):
                ax.spines[side].set_visible(False)
            ax.tick_params(width=0.6, length=2.5)
            ax.set_ylabel(f"Row {row}", labelpad=2)
        _annotate_timeline(axes, rows, alerts, stall_spans, record, us)
        axes[-1].set_xlabel("Time since the first activation (\u00b5s)")
        fig.suptitle("PRAC Timeline", fontsize=10, y=0.995)
        fig.text(0.015, 0.5, "Counter value", rotation=90, va="center")
        fig.subplots_adjust(left=0.22, right=0.98, top=0.93, bottom=0.14)
        fig.savefig(out_path)
        plt.close(fig)


def _annotate_timeline(
    axes: np.ndarray,
    rows: List[int],
    alerts: Dict[int, List[float]],
    stall_spans: List[Tuple[float, float]],
    record: Dict[str, Any],
    us: Callable[[float], float],
) -> None:
    """Labels the subplots in place of a legend.

    Alerts get an arrow and a label above the counter on the rows that raised
    them, each stall a double-headed arrow with a label below it, and the
    second row's reset an arrow to where its counter dropped.
    """
    arrow = {"arrowstyle": "-|>", "color": "black", "linewidth": 0.7}
    top, bottom = axes[0], axes[-1]
    for ax, row in ((top, rows[0]), (bottom, rows[-1])):
        for x in alerts[row]:
            # Text sits on the side with room: right of an early alert, left
            # of a late one.
            side = 1 if ax is top else -1
            ax.annotate(
                "",
                xy=(x + side * 0.05, 1200),
                xytext=(x + side * 0.9, 1200),
                arrowprops=arrow,
            )
            ax.text(
                x + side * 0.95,
                1200,
                "Alert raised",
                ha="left" if side > 0 else "right",
                va="center",
            )
    for start, stop in stall_spans:
        top.annotate(
            "",
            xy=(start, 520),
            xytext=(stop, 520),
            arrowprops={**arrow, "arrowstyle": "<|-|>"},
        )
        top.text((start + stop) / 2, 430, "Bank stalled", ha="center", va="top")
    row = rows[1]
    drop = us(
        min(
            clk
            for kind, r, count, clk in record["events"]
            if kind == "RFM" and r == row and count > 0
        )
    )
    axes[1].annotate(
        "",
        xy=(drop + 0.03, 600),
        xytext=(drop + 0.7, 600),
        arrowprops=arrow,
    )
    axes[1].text(drop + 0.75, 600, "Row refreshed", ha="left", va="center")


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

    protocol = records.get(PROTOCOL_TRIAL)
    if config.rows:
        table = hammer_table(config, records)
        table.to_csv(out / "hammer.csv", index=False)
        plot_hammer(config, table, out / "hammer.pdf")
        print(table.to_string(index=False))
        print(f"bound: {config.bound}")
    if protocol is not None:
        pd.DataFrame(protocol["checks"]).to_csv(
            out / "protocol.csv", index=False
        )
        plot_protocol(config, protocol, out / "protocol.pdf")
    plot_timeline(
        config, records[TIMELINE_TRIAL], out / f"{config.defense}-timeline.pdf"
    )

    for check in protocol["checks"] if protocol else []:
        print(
            f"{check['property']}: {check['passed']}/{check['total']} "
            f"({check['measured']}; specified {check['spec']})"
        )
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
