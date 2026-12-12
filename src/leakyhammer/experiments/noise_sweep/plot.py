"""Tables, CSVs and figures for a finished noise sweep.

Example:
    python -m leakyhammer.experiments.noise_sweep.plot --config default
"""

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import matplotlib

# Headless-safe; must be selected before pyplot is first imported.
matplotlib.use("Agg")

import matplotlib.pyplot as plt
import pandas as pd

from leakyhammer import metrics, results
from leakyhammer.experiments.noise_sweep.main import (
    EXPERIMENT,
    NoiseVariant,
    SweepConfig,
    load_config,
    trials,
)
from leakyhammer.metrics import SimResult, Summary, summarize

CSV_COLUMNS = ["rate", "pattern", "sent", "received", "time", "errors"]
"""Columns of the per-defense CSVs, as the figure code reads them."""


def capacity_by_rate(frame: pd.DataFrame, msg_bytes: int) -> pd.DataFrame:
    """Returns mean error rate, raw rate and capacity at each noise rate.

    One row per distinct "rate" in "frame" (0 is the no-noise baseline),
    averaged over the data patterns. Capacity is computed from the mean error
    rate, as in "metrics.summarize".
    """
    num_bits = msg_bytes * 8
    rows = []
    for rate, group in frame[frame["errors"] >= 0].groupby("rate"):
        ber = group["errors"].mean() / num_bits
        raw = metrics.raw_kbps(num_bits, group["time"].mean())
        rows.append(
            {
                "rate": int(rate),
                "ber": ber,
                "raw_kbps": raw,
                "capacity_kbps": metrics.capacity_kbps(raw, ber),
            }
        )
    return pd.DataFrame(
        rows, columns=["rate", "ber", "raw_kbps", "capacity_kbps"]
    )


def plot_capacity(
    frame: pd.DataFrame,
    out_path: Union[str, Path],
    msg_bytes: int,
    title: str,
) -> Dict[int, float]:
    """Plots error rate and capacity against the background-noise rate.

    The x axis is the noise generator's rate in activations per window, as
    measured (0 is no noise); nothing is normalized or annotated beyond the
    data. Returns the capacity in Kbps at each rate.

    - frame: rows with columns rate, errors and time (see "frame").
    - out_path: where to save the figure.
    - msg_bytes: message length in bytes, used for the bit rate.
    - title: what the figure shows, e.g. the variant's label.
    """
    curve = capacity_by_rate(frame, msg_bytes)
    fig, ax1 = plt.subplots(figsize=(7, 2.6))
    ax1.plot(
        curve["rate"],
        curve["ber"],
        color="blue",
        marker="o",
        linewidth=2,
        label="Error rate",
    )
    ax1.set_xlabel("Noise rate (activations per window)", fontsize=12)
    ax1.set_ylabel("Error rate", fontsize=12)
    ax1.set_ylim(-0.01, 0.51)

    ax2 = ax1.twinx()
    ax2.plot(
        curve["rate"],
        curve["capacity_kbps"],
        color="red",
        marker="s",
        linewidth=2,
        label="Capacity",
    )
    ax2.set_ylabel("Capacity (Kbps)", fontsize=12)
    ax2.set_ylim(0, max(curve["raw_kbps"].max(), 1) * 1.05)

    lines = ax1.get_lines() + ax2.get_lines()
    fig.legend(
        lines,
        [line.get_label() for line in lines],
        loc="upper center",
        bbox_to_anchor=(0.5, 1.08),
        ncol=2,
        frameon=False,
        fontsize=11,
    )
    ax1.set_title(title, fontsize=11, pad=24)
    plt.tight_layout()
    plt.savefig(str(out_path), dpi=300, bbox_inches="tight")
    plt.close(fig)
    return dict(zip(curve["rate"], curve["capacity_kbps"]))


def _sim_result(record: Dict[str, Any]) -> SimResult:
    """Rebuilds a "SimResult" from a stored record."""
    return SimResult(
        sent=record["sent"],
        received=record["received"],
        txn_time_ns=record["txn_time_ns"],
        errors=record["errors"],
        resyncs=record["resyncs"],
        min_sleep_assert=record["min_sleep_assert"],
    )


def collect(
    config: SweepConfig, batch: Path, variant: NoiseVariant
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Returns the variant's records in config order, and missing trial ids."""
    found: List[Dict[str, Any]] = []
    missing: List[str] = []
    for trial in trials(config):
        if trial.variant != variant:
            continue
        record = results.load_record(batch / trial.id)
        if record is None:
            missing.append(trial.id)
        else:
            found.append(record)
    return found, missing


def frame(records: Sequence[Dict[str, Any]]) -> pd.DataFrame:
    """Returns records as a table with the CSV columns."""
    return pd.DataFrame(
        [
            {
                "rate": r["params"]["noise_rate"],
                "pattern": r["params"]["pattern"],
                "sent": r["sent"],
                "received": r["received"],
                "time": r["txn_time_ns"],
                "errors": r["errors"],
            }
            for r in records
        ],
        columns=CSV_COLUMNS,
    )


def summarize_records(
    records: Sequence[Dict[str, Any]], msg_bytes: int
) -> Optional[Summary]:
    """Returns the aggregate of records, or None when there are none."""
    if not records:
        return None
    return summarize([_sim_result(r) for r in records], msg_bytes * 8)


def report(config: SweepConfig, batch: Path) -> List[str]:
    """Returns the summary table, one line per variant and kind."""
    lines = [
        f"{'variant':<24}{'kind':<10}{'raw Kbps':>10}{'mean BER':>10}"
        f"{'cap Kbps':>10}{'runs':>6}"
    ]
    for variant in config.variants:
        records, missing = collect(config, batch, variant)
        for kind, rate_test in (
            ("baseline", lambda r: r["params"]["noise_rate"] == 0),
            ("noise", lambda r: r["params"]["noise_rate"] > 0),
        ):
            subset = [r for r in records if rate_test(r)]
            try:
                s = summarize_records(subset, config.msg_bytes)
            except ValueError as exc:
                lines.append(f"{variant.label:<24}{kind:<10}  {exc}")
                continue
            if s is None:
                continue
            lines.append(
                f"{variant.label:<24}{kind:<10}{s.raw_kbps:>10.2f}"
                f"{s.ber:>10.4f}{s.capacity_kbps:>10.3f}{len(subset):>6}"
            )
        if missing:
            lines.append(f"{variant.label:<24}missing {len(missing)} trials")
    return lines


_SWAPS_RE = re.compile(r"(rss|srs)_num_swaps:\s*(\d+)")
"""The RRS or SRS plugin's end-of-run swap total, printed in the log."""

_RESWAPS_RE = re.compile(r"rss_num_reswaps:\s*(\d+)")
"""RRS's end-of-run count of pairs moved again within an epoch."""

THRESHOLD_KEYS = ("rss_threshold", "swap_threshold")
"""The swap threshold T_S's plugin parameter: RRS's, then SRS's."""

_HEADER_COLOR = "#4472c4"
"""Header-row fill of the slide-style threshold table."""

_ROW_ALT_COLOR = "#d9e1f2"
"""Alternate-row fill of the threshold table."""


def parse_swap_triggers(log_path: Union[str, Path]) -> Optional[int]:
    """Returns how often RRS's or SRS's swap threshold fired, or None.

    One trigger is one mitigation, the row-swap analogue of a time-based
    defense's mitigation count (e.g. TPRAC's aggressor back-offs). The
    plugins count swaps, not triggers, and every swap moves two rows. SRS
    makes one swap per trigger (it counts its place-backs separately), so its
    triggers are its swaps. RRS makes two swaps when a row it swapped earlier
    in the epoch triggers again (a reswap: the row and its partner each move
    to a new row) and counts that trigger once more as a reswap, so its
    triggers are its swaps minus its reswaps. Both are Ramulator statistics
    printed at the end of every run.
    """
    try:
        text = Path(log_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    swaps = _SWAPS_RE.search(text)
    if swaps is None:
        return None
    if swaps.group(1) == "srs":
        return int(swaps.group(2))
    reswaps = _RESWAPS_RE.search(text)
    if reswaps is None:
        return None
    return int(swaps.group(2)) - int(reswaps.group(1))


@dataclass(frozen=True)
class ThresholdRow:
    """One row of the swap-threshold table.

    - threshold (str): the swap threshold T_S (or the variant label).
    - window_us (float): the attack's window per transmitted bit, in us.
    - triggers (float | None): mean swap triggers over the baseline runs
      (ABO analogue).
    - ber (float | None): baseline mean bit error rate.
    - capacity (float | None): baseline channel capacity, Kbps.
    - capacity_noise (float | None): capacity under background noise, Kbps.
    """

    threshold: str
    window_us: float
    triggers: Optional[float]
    ber: Optional[float]
    capacity: Optional[float]
    capacity_noise: Optional[float]


def _safe_summary(
    records: Sequence[Dict[str, Any]], msg_bytes: int
) -> Optional[Summary]:
    """Returns the aggregate of records, or None if empty or a run failed."""
    try:
        return summarize_records(records, msg_bytes)
    except ValueError:
        return None


def _mean_baseline_triggers(
    config: SweepConfig, batch: Path, variant: NoiseVariant
) -> Optional[float]:
    """Returns a variant's mean swap triggers over its no-noise trials."""
    counts: List[int] = []
    for trial in trials(config):
        if trial.variant != variant or trial.noise_rate is not None:
            continue
        count = parse_swap_triggers(batch / trial.id / "sim.log")
        if count is not None:
            counts.append(count)
    return sum(counts) / len(counts) if counts else None


def _is_number(text: str) -> bool:
    """Returns whether "text" parses as a number."""
    try:
        float(text)
    except ValueError:
        return False
    return True


def threshold_rows(config: SweepConfig, batch: Path) -> List[ThresholdRow]:
    """Returns one table row per variant, in ascending T_S.

    Rows are labelled by the swap threshold T_S (a "THRESHOLD_KEYS" override)
    when present, else by the variant's full label. When every row has a
    T_S they are sorted by it, since a config may list its longest runs first
    to finish sooner; otherwise they keep the config's order.
    """
    rows: List[ThresholdRow] = []
    for variant in config.variants:
        overrides = dict(variant.overrides)
        threshold = next(
            (overrides[k] for k in THRESHOLD_KEYS if k in overrides), None
        )
        label = str(threshold) if threshold is not None else variant.label
        records, _ = collect(config, batch, variant)
        base = [r for r in records if r["params"]["noise_rate"] == 0]
        noisy = [r for r in records if r["params"]["noise_rate"] > 0]
        base_summary = _safe_summary(base, config.msg_bytes)
        noise_summary = _safe_summary(noisy, config.msg_bytes)
        rows.append(
            ThresholdRow(
                threshold=label,
                window_us=variant.window_ns / 1000.0,
                triggers=_mean_baseline_triggers(config, batch, variant),
                ber=base_summary.ber if base_summary else None,
                capacity=base_summary.capacity_kbps if base_summary else None,
                capacity_noise=(
                    noise_summary.capacity_kbps if noise_summary else None
                ),
            )
        )
    if all(_is_number(row.threshold) for row in rows):
        rows.sort(key=lambda row: float(row.threshold))
    return rows


def _cell(value: Optional[float], kind: str) -> str:
    """Formats a table value; a hyphen marks a missing one."""
    if value is None:
        return "-"
    if kind == "window":
        return f"{value:g}"
    if kind == "count":
        return f"{round(value)}"
    if kind == "ber":
        return f"{value:.3f}"
    return f"{value:.1f}"  # capacity, Kbps


def defense_name(config: SweepConfig) -> str:
    """Returns the swept defenses' plugin names for titles, e.g. "SRS".

    The plugin name, not the defense's, so an attack variant such as
    "srs_low" is titled by the defense it attacks.
    """
    names: List[str] = []
    for variant in config.variants:
        spec = variant.spec
        name = spec.plugin_impl or spec.name.upper()
        if name not in names:
            names.append(name)
    return "/".join(names)


def threshold_caption(rows: Sequence[ThresholdRow], defense: str) -> str:
    """Returns a one-line summary for the table.

    It names the thresholds, the baseline capacity range and whether the
    attack's window was fixed or varied with T_S, because a fixed window can
    starve the sender at high T_S and make the channel look closed.
    """
    scored = [r for r in rows if r.capacity is not None]
    if not scored:
        return f"{defense} swap-threshold sweep (incomplete)."
    windows = sorted({r.window_us for r in rows})
    if len(windows) == 1:
        window_note = f"fixed {windows[0]:g} µs window"
    else:
        window_note = (
            f"window scaled with T_S ({windows[0]:g}-{windows[-1]:g} µs)"
        )
    first, last = scored[0].threshold, scored[-1].threshold
    thresholds = first if first == last else f"{first}-{last}"
    low = f"{min(r.capacity for r in scored):.1f}"
    high = f"{max(r.capacity for r in scored):.1f}"
    capacity = low if low == high else f"{low}-{high}"
    return (
        f"{defense}, T_S {thresholds}: baseline capacity {capacity} Kbps; "
        f"{window_note}."
    )


def plot_threshold_table(
    rows: Sequence[ThresholdRow],
    out_path: Union[str, Path],
    defense: str,
    caption: Optional[str] = None,
) -> None:
    """Draws a defense's swap-threshold results as a slide-style table.

    A blue header and alternating row shading; one row per swap threshold with
    its window, mean swap triggers, baseline BER, baseline capacity and noise
    capacity, and an optional takeaway caption below.
    """
    headers = [
        "T_S",
        "Window\n(µs)",
        "Swap\ntriggers",
        "BER",
        "Capacity\n(Kbps)",
        "Capacity, noise\n(Kbps)",
    ]
    cells = [
        [
            row.threshold,
            _cell(row.window_us, "window"),
            _cell(row.triggers, "count"),
            _cell(row.ber, "ber"),
            _cell(row.capacity, "cap"),
            _cell(row.capacity_noise, "cap"),
        ]
        for row in rows
    ]
    fig, ax = plt.subplots(figsize=(9.5, 1.4 + 0.5 * len(rows)))
    ax.axis("off")
    ax.set_title(
        f"{defense}: LeakyHammer vs. swap threshold (T_S)",
        fontsize=14,
        fontweight="bold",
        color="#c55a11",
        pad=16,
    )
    table = ax.table(
        cellText=cells, colLabels=headers, cellLoc="center", loc="center"
    )
    table.auto_set_font_size(False)
    table.set_fontsize(11)
    table.scale(1, 1.7)
    for (row_idx, _col), cell in table.get_celld().items():
        cell.set_edgecolor("#bfbfbf")
        if row_idx == 0:
            cell.set_facecolor(_HEADER_COLOR)
            cell.set_text_props(color="white", fontweight="bold")
        else:
            cell.set_facecolor("white" if row_idx % 2 else _ROW_ALT_COLOR)
    if caption:
        fig.text(
            0.5,
            0.01,
            caption,
            ha="center",
            va="bottom",
            fontsize=9,
            wrap=True,
            bbox=dict(boxstyle="round", fc="white", ec="#808080"),
        )
    fig.savefig(str(out_path), dpi=200, bbox_inches="tight")
    plt.close(fig)


def write_outputs(
    config: SweepConfig, batch: Path, out: Path, figures: bool = True
) -> None:
    """Writes per-variant CSVs (and figures) into "out"."""
    out.mkdir(parents=True, exist_ok=True)
    for variant in config.variants:
        records, _ = collect(config, batch, variant)
        base = [r for r in records if r["params"]["noise_rate"] == 0]
        noisy = [r for r in records if r["params"]["noise_rate"] > 0]
        if base:
            frame(base).to_csv(out / f"ber_{variant.name}.csv", index=False)
        if noisy:
            frame(noisy).to_csv(
                out / f"noise_ber_{variant.name}.csv", index=False
            )
        usable = [r for r in records if r["status"] == "ok"]
        if figures and len({r["params"]["noise_rate"] for r in usable}) > 1:
            plot_capacity(
                frame(usable),
                out / f"noise_{variant.name}.pdf",
                config.msg_bytes,
                variant.label,
            )


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Command-line entry point; returns the process exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--config", required=True, help="config name or YAML path"
    )
    parser.add_argument("--batch", default=None)
    parser.add_argument(
        "--out", default=None, help="output dir (default: <batch>/analysis)"
    )
    parser.add_argument(
        "--no-figures", action="store_true", help="CSVs and table only"
    )
    parser.add_argument(
        "--table-figure",
        action="store_true",
        help="also write the slide-style swap-threshold table figure",
    )
    args = parser.parse_args(argv)

    config = load_config(args.config)
    batch = results.batch_dir(EXPERIMENT, args.batch or config.name)
    if not batch.is_dir():
        print(f"No results at {batch}; run the sweep first", file=sys.stderr)
        return 1
    print("\n".join(report(config, batch)))
    out = Path(args.out) if args.out else batch / "analysis"
    write_outputs(config, batch, out, figures=not args.no_figures)
    print(f"wrote CSVs{'' if args.no_figures else ' and figures'} to {out}")
    if args.table_figure:
        rows = threshold_rows(config, batch)
        defense = defense_name(config)
        caption = threshold_caption(rows, defense)
        for suffix in ("pdf", "png"):
            path = out / f"threshold_table.{suffix}"
            plot_threshold_table(rows, path, defense, caption)
            print(f"table figure -> {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
