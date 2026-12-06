"""The latency-over-time figure for a finished swap-latency batch.

One panel per profile: every spy probe's latency as a line, each probe drawn
at the middle of the time it took (so a stall is a symmetric peak as wide as
the stall), each window shaded and labelled with what the victim sent and how
many swaps the spy counted, the spy's swap threshold, and a dot on each swap
stall. Also prints the swaps the RRS plugin itself logged (with debug on) and
which program's row triggered each.

Example:
    python -m leakyhammer.experiments.swap_latency.plot --config default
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

from leakyhammer import results
from leakyhammer.experiments.swap_latency.main import (
    EXPERIMENT,
    SWAP_FLOOR_NS,
    load_config,
    trials,
)

DRAM_TCK_NS = 0.625
"""DDR5-3200AN clock period: converts the plugin's controller cycles to ns."""

VICTIM_ROWS = (0, 1)
"""The victim's row pair (attacks/rrs/victim.cc)."""

SPY_ROWS = (8, 9)
"""The spy's rows (attacks/rrs/spy.cc)."""


def swap_owner(row: int) -> str:
    """Returns which program's row a logged swap was triggered on."""
    if row in VICTIM_ROWS:
        return "victim"
    if row in SPY_ROWS:
        return "spy"
    return "other"


def swap_events(record: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Returns the plugin-logged swaps with a time in us and an owner.

    The time is controller cycles times the DRAM clock period, minus the
    first window's start, so it lines up approximately with the figure's axis.
    """
    found = []
    for swap in record.get("swaps") or []:
        t_us = (swap["clk"] * DRAM_TCK_NS - record["t0_ns"]) / 1000.0
        found.append(
            {
                "t_us": round(t_us, 2),
                "src": swap["src"],
                "dst": swap["dst"],
                "owner": swap_owner(swap["src"]),
            }
        )
    return found


def summary(record: Dict[str, Any]) -> Dict[str, Any]:
    """Returns the numbers a recording's panel shows, for printing."""
    lats = [lat for _, lat in record["samples"]]
    stalls = [lat for lat in lats if lat > SWAP_FLOOR_NS]
    quiet = [lat for lat in lats if lat <= SWAP_FLOOR_NS]
    return {
        "probes": len(lats),
        "swap_stalls": len(stalls),
        "median_stall_ns": statistics.median(stalls) if stalls else None,
        "max_stall_ns": max(stalls) if stalls else None,
        "max_other_ns": max(quiet) if quiet else None,
    }


def window_errors(record: Dict[str, Any]) -> List[int]:
    """Returns the windows whose spy count disagrees with what was sent.

    A window agrees when the spy saw at least one swap exactly when the victim
    was active in it (level 1 or 2), and none when it was idle (level 0).
    """
    levels = record["params"]["levels"]
    return [
        i
        for i, (level, count) in enumerate(zip(levels, record["counts"]))
        if (int(level) > 0) != (count > 0)
    ]


def plot_latency(
    records: Sequence[Dict[str, Any]],
    out_path: str,
    start_us: Optional[float] = None,
) -> None:
    """Draws one clean latency-over-time panel per record to "out_path".

    Each panel is a single trace of probe latency against time: a low, flat
    baseline of ordinary accesses with a tall peak wherever a swap stalled the
    channel. Swap peaks are marked and the shortest (one swap) is annotated;
    a faint line marks the baseline, and a dashed line marks the swap-count
    threshold (SWAP_FLOOR_NS), above which a probe counts as a swap -- so both
    single and double swaps sit above it. There is no per-window shading or
    labelling; the per-window counts and misreads are printed by "main".

    "start_us" crops every panel's x-axis to begin at that time (microseconds),
    trimming the quiet lead-in; None shows the whole trace.
    """
    line_color = "#3a3f44"
    stall_color = "#d1495b"
    baseline_color = "#9aa0a6"
    threshold_color = "#8a8a8a"

    fig, axes = plt.subplots(
        len(records),
        1,
        figsize=(10, 2.8 * len(records)),
        squeeze=False,
    )
    top = max(lat for r in records for _, lat in r["samples"])
    ymax = top * 1.3
    for ax, record in zip(axes[:, 0], records):
        params = record["params"]
        window_us = params["txn_period_ns"] / 1000.0
        starts = [t / 1000.0 for t in record["window_starts"]]
        # Left edge of the visible axis; labels anchor here so the crop does
        # not push them off-screen.
        left_x = starts[0] if start_us is None else start_us

        times = [t / 1000.0 for t, _ in record["samples"]]
        lats = [lat for _, lat in record["samples"]]
        # Each probe spans [start, start + latency]; drawing it at the middle
        # makes a stall a symmetric peak as wide as the stall itself.
        middles = [t + lat / 2000.0 for t, lat in zip(times, lats)]
        ax.plot(middles, lats, color=line_color, linewidth=1.0, zorder=2)

        stalls = [
            (t, lat) for t, lat in zip(middles, lats) if lat > SWAP_FLOOR_NS
        ]
        if stalls:
            ax.scatter(
                [t for t, _ in stalls],
                [lat for _, lat in stalls],
                color=stall_color,
                s=40,
                zorder=3,
                edgecolors="white",
                linewidths=0.8,
            )

        quiet = [lat for lat in lats if lat <= SWAP_FLOOR_NS]
        if quiet:
            baseline = statistics.median(quiet)
            ax.axhline(
                baseline,
                color=baseline_color,
                linewidth=0.8,
                linestyle=(0, (1, 3)),
                zorder=1,
            )
            # Float the label above the refresh bumps, not on the trace.
            ax.text(
                left_x,
                max(quiet) * 1.5,
                f"normal access ~{baseline:.0f} ns",
                va="bottom",
                ha="left",
                fontsize=8,
                color=baseline_color,
            )

        # The swap-count threshold: a probe slower than this counts as a swap,
        # so both single (~2 us) and double (~4.5 us) swaps clear it.
        ax.axhline(
            SWAP_FLOOR_NS,
            color=threshold_color,
            linewidth=0.9,
            linestyle="--",
            zorder=1,
        )
        ax.text(
            left_x,
            SWAP_FLOOR_NS,
            f"counts as a swap  >{SWAP_FLOOR_NS} ns",
            va="bottom",
            ha="left",
            fontsize=8,
            color=threshold_color,
        )

        visible_stalls = [s for s in stalls if s[0] >= left_x]
        if visible_stalls:
            # Annotate the shortest stall: one swap, the unit the taller
            # double-swap peaks are two of. Its tip sits in clear space.
            peak_t, peak_lat = min(visible_stalls, key=lambda s: s[1])
            ax.annotate(
                f"one swap ~{peak_lat / 1000.0:.1f} µs",
                xy=(peak_t, peak_lat),
                xytext=(0, 14),
                textcoords="offset points",
                ha="center",
                va="bottom",
                fontsize=8,
                color=stall_color,
                arrowprops=dict(arrowstyle="-", color=stall_color, lw=0.8),
                annotation_clip=False,
            )

        ax.set_title(
            "RRS: probe latency over time",
            loc="left",
            fontsize=11,
        )
        ax.set_ylabel("Latency (ns)")
        ax.set_ylim(0, ymax)
        ax.set_xlim(left_x, starts[-1] + window_us)
        ax.set_xlabel("Time since first window (µs)")
        ax.grid(axis="y", color="#ececec", linewidth=0.8)
        ax.set_axisbelow(True)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
    fig.tight_layout()
    fig.savefig(out_path)
    plt.close(fig)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Draws a finished batch's figure; returns the exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--config", required=True, help="config name or YAML path"
    )
    parser.add_argument(
        "--batch", default=None, help="batch name (default: config name)"
    )
    parser.add_argument(
        "--from-us",
        type=float,
        default=None,
        help="crop every panel's x-axis to start at this time (microseconds)",
    )
    args = parser.parse_args(argv)

    config = load_config(args.config)
    batch = results.batch_dir(EXPERIMENT, args.batch or config.name)
    records: List[Dict[str, Any]] = []
    for trial in trials(config):
        record = results.load_record(batch / trial.id)
        if record is None or record["status"] != "ok":
            print(f"missing or failed recording: {trial.id}", file=sys.stderr)
            return 1
        records.append(record)
        print(f"{trial.id}: {summary(record)}")
        print(f"  sent   {' '.join(record['params']['levels'])}")
        print(f"  counts {' '.join(str(c) for c in record['counts'])}")
        print(f"  misread windows: {window_errors(record)}")
        events = swap_events(record)
        if record.get("swaps") is None:
            print("  plugin swaps: not logged (set debug: true in the config)")
        else:
            print(f"  plugin swaps ({len(events)}):")
            for event in events:
                print(
                    f"    t~{event['t_us']:>7} us  row {event['src']} -> "
                    f"{event['dst']}  ({event['owner']})"
                )

    for suffix in ("pdf", "png"):
        out_path = str(Path(batch) / f"figure.{suffix}")
        plot_latency(records, out_path, start_us=args.from_us)
        print(f"figure -> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
