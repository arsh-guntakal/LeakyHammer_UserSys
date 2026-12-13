"""Draws the DREAM-R rerun figures and summary table from the trial data."""

import csv
import json
import math
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = Path(__file__).resolve().parent
"""This folder: data/ is read from it, figures/ and summary.csv go into it."""

ON = "dream_r"
"""Variant with DREAM-R's DRFMsb enabled."""

OFF = "dream_r_atm_threshold1000000000_mint_window100000000"
"""Control variant: MINT and ATM never trigger, so no DRFMsb fires."""

PATTERNS = ["0x00", "0x55", "0xAA", "0xFF"]
"""Data patterns of the sweep."""

RATES = [0, 600, 325, 200, 100]
"""Noise rates (ns between noise accesses); 0 is the no-noise baseline."""

INK = "#2B3A55"
"""Single ink colour shared with the PRAC/TPRAC figures."""

_COUNTS = re.compile(r"\[RECV\] Counts:\s*([-\d ]+)")
_DRFM = re.compile(r"dream_r_num_drfm:\s*(\d+)")

plt.rcParams.update(
    {
        "font.family": "serif",
        "font.serif": ["Times New Roman", "Times", "DejaVu Serif"],
        "mathtext.fontset": "stix",
        "font.size": 8,
        "axes.linewidth": 0.8,
        "pdf.fonttype": 42,
    }
)


def load(trial: str) -> Tuple[Dict, List[int], Optional[int]]:
    """Returns a trial's record, per-window counts and DRFMsb command count."""
    folder = HERE / "data" / trial
    record = json.loads((folder / "result.json").read_text())
    log = (folder / "sim.log").read_text(errors="replace")
    match = _COUNTS.search(log)
    counts = [int(x) for x in match.group(1).split()] if match else []
    drfm = _DRFM.search(log)
    return record, counts, int(drfm.group(1)) if drfm else None


def entropy(p: float) -> float:
    """Returns the binary entropy of p in bits."""
    if p in (0.0, 1.0):
        return 0.0
    return -p * math.log2(p) - (1 - p) * math.log2(1 - p)


def summary_rows() -> List[Dict[str, object]]:
    """Returns one summary row per (variant, noise rate) present in data/."""
    rows = []
    for variant in (ON, OFF, "nomitig", "rfm"):
        for rate in RATES:
            records, drfms = [], []
            for pattern in PATTERNS:
                trial = f"{variant}_p{pattern}_r{rate}"
                if not (HERE / "data" / trial).exists():
                    continue
                record, _, drfm = load(trial)
                records.append(record)
                if drfm is not None:
                    drfms.append(drfm)
            if not records:
                continue
            ber = sum(r["ber"] for r in records) / len(records)
            alternating = [
                r["ber"]
                for r in records
                if r["params"]["pattern"] in ("0x55", "0xAA")
            ]
            bits = len(records[0]["sent"])
            raw_kbps = bits / (records[0]["txn_time_ns"] * 1e-9) / 1e3
            rows.append(
                {
                    "variant": variant,
                    "noise_rate_ns": rate,
                    "ber_all": round(ber, 3),
                    "ber_alternating": round(
                        sum(alternating) / len(alternating), 3
                    ),
                    "capacity_kbps": round(raw_kbps * (1 - entropy(ber)), 1),
                    "drfmsb_commands": sum(drfms) if drfms else "",
                }
            )
    return rows


def window_figure() -> None:
    """Plots per-window probe hits for 0x55, DRFMsb on versus disabled."""
    windows = 48
    fig, axes = plt.subplots(2, 1, figsize=(3.4, 2.6), sharex=True)
    panels = [(ON, "DREAM-R"), (OFF, "DREAM-R, DRFMsb disabled")]
    for ax, (variant, label) in zip(axes, panels):
        _, counts, _ = load(f"{variant}_p0x55_r0")
        shown = counts[:windows]
        # 0x55 sends 0,1,0,1,...: the sender hammers in odd windows.
        for i in range(1, windows, 2):
            ax.axvspan(i - 0.5, i + 0.5, color="#E6E8EC", lw=0)
        ax.plot(range(len(shown)), shown, color=INK, lw=0.8, marker="o", ms=2.2)
        ax.set_ylim(0, 8)
        ax.set_yticks([0, 4, 8])
        ax.set_xlim(-0.5, windows - 0.5)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        ax.text(0.02, 1.0, label, transform=ax.transAxes, va="top", ha="left")
    axes[-1].set_xlabel("Transmission window (bit index)")
    fig.supylabel("Probe hits per window", fontsize=8, x=0.01)
    fig.tight_layout(rect=(0.03, 0, 1, 1), h_pad=0.4, pad=0.2)
    for ext in ("pdf", "png"):
        fig.savefig(HERE / "figures" / f"dream_r_windows.{ext}", dpi=300)


def sweep_figure(rows: List[Dict[str, object]]) -> None:
    """Plots BER (on and disabled) and DRFMsb commands across noise rates."""
    by_key = {(r["variant"], r["noise_rate_ns"]): r for r in rows}
    x = list(range(len(RATES)))
    fig, ax = plt.subplots(figsize=(3.4, 2.2))
    (on_line,) = ax.plot(
        x,
        [by_key[(ON, r)]["ber_all"] for r in RATES],
        color=INK,
        lw=1.0,
        marker="o",
        ms=4,
        label="BER, DRFMsb on",
    )
    (off_line,) = ax.plot(
        x,
        [by_key[(OFF, r)]["ber_all"] for r in RATES],
        color=INK,
        lw=1.0,
        ls=":",
        marker="o",
        ms=4,
        markerfacecolor="white",
        label="BER, DRFMsb disabled",
    )
    ax.set_ylim(0, 0.55)
    ax.set_ylabel("Bit error rate")
    ax.set_xticks(x)
    ax.set_xticklabels(["None", "600", "325", "200", "100"])
    ax.set_xlabel("Background noise (ns between accesses)")
    ax.spines["top"].set_visible(False)
    drfm = [by_key[(ON, r)]["drfmsb_commands"] for r in RATES]
    ax2 = ax.twinx()
    (drfm_line,) = ax2.plot(
        x,
        drfm,
        color=INK,
        lw=1.0,
        ls="--",
        marker="s",
        ms=4,
        markerfacecolor="white",
        label="DRFMsb commands (4 patterns)",
    )
    ax2.set_ylabel("DRFMsb commands")
    ax2.set_ylim(0, max(drfm) * 1.3)
    ax2.spines["top"].set_visible(False)
    ax.legend(
        handles=[on_line, off_line, drfm_line],
        loc="lower left",
        frameon=False,
        fontsize=7,
    )
    fig.tight_layout()
    for ext in ("pdf", "png"):
        fig.savefig(HERE / "figures" / f"dream_r_sweep.{ext}", dpi=300)


def main() -> int:
    """Writes summary.csv and both figures; returns the exit status."""
    rows = summary_rows()
    with (HERE / "summary.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (HERE / "figures").mkdir(exist_ok=True)
    window_figure()
    sweep_figure(rows)
    return 0


if __name__ == "__main__":
    sys.exit(main())
