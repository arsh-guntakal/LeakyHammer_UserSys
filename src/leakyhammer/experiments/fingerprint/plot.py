"""Classifier, validity check and confusion-matrix figure for a batch.

The spy produces one swap-count trace per visit. This module asks whether
those traces identify the website: it labels each trace by nearest neighbour
(leave-one-out, L1 distance) and reports the accuracy and a confusion matrix.
It also runs the attack-validity check the project requires before a channel
result is believed.

Example:
    python -m leakyhammer.experiments.fingerprint.plot --config default
"""

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import matplotlib

# Headless-safe; must be selected before pyplot is first imported.
matplotlib.use("Agg")

import matplotlib.pyplot as plt
import numpy as np
import seaborn as sns

from leakyhammer import results
from leakyhammer.experiments.fingerprint.main import (
    EXPERIMENT,
    FingerprintConfig,
    load_config,
    trials,
)


@dataclass(frozen=True)
class Dataset:
    """The ok visits of a batch, as parallel lists.

    - labels (list[str]): the profile each trace came from.
    - traces (np.ndarray): one row per visit, one column per window.
    - classes (list[str]): profile names, in the config's order.
    - rates (list[int]): the noise rate of each visit (0 is a clean visit).
    """

    labels: List[str]
    traces: np.ndarray
    classes: List[str]
    rates: List[int]


def load_dataset(config: FingerprintConfig, batch: Path) -> Dataset:
    """Loads every finished visit of a batch into a Dataset."""
    labels: List[str] = []
    rows: List[List[int]] = []
    rates: List[int] = []
    for trial in trials(config):
        record = results.load_record(batch / trial.id)
        if record is None or record["status"] != "ok":
            continue
        labels.append(record["params"]["profile"])
        rows.append(record["trace"])
        rates.append(int(record["params"]["noise_rate"]))
    classes = [name for name, _ in config.profiles]
    return Dataset(labels, np.array(rows, dtype=float), classes, rates)


def classify_leave_one_out(dataset: Dataset) -> List[str]:
    """Returns a nearest-neighbour label for each trace, holding it out.

    Distance is L1 over the per-window counts. The held-out trace itself is
    excluded, so a profile needs at least two visits to ever be predicted.
    """
    traces, labels = dataset.traces, dataset.labels
    predictions: List[str] = []
    for i in range(len(labels)):
        distances = np.abs(traces - traces[i]).sum(axis=1)
        distances[i] = np.inf
        predictions.append(labels[int(np.argmin(distances))])
    return predictions


def accuracy(labels: Sequence[str], predictions: Sequence[str]) -> float:
    """Returns the fraction of traces labelled with the right profile."""
    if not labels:
        return 0.0
    hits = sum(1 for a, b in zip(labels, predictions) if a == b)
    return hits / len(labels)


def confusion_matrix(
    labels: Sequence[str], predictions: Sequence[str], classes: Sequence[str]
) -> np.ndarray:
    """Returns a true-by-predicted count matrix in "classes" order."""
    index = {name: i for i, name in enumerate(classes)}
    matrix = np.zeros((len(classes), len(classes)), dtype=int)
    for true, pred in zip(labels, predictions):
        matrix[index[true], index[pred]] += 1
    return matrix


# The spy re-activates its probe row across refreshes, so even an idle victim
# leaves a small, victim-independent self-trigger floor. The check only
# requires that floor to be small relative to a window: fewer than one swap
# every two idle windows. It is a constant offset, so it does not leak.
SELF_TRIGGER_MAX_PER_WINDOW = 0.5
"""How often the spy may self-trigger on an idle, noiseless victim and still
count as quiet (swaps per window)."""


def _clean_mean_total(
    dataset: Dataset, levels_of: Dict[str, str], want: str
) -> Optional[float]:
    """Returns the mean swap total of the "want"-levels profile, clean visits.

    "want" is the uniform level string (all "0" or all "2"). Only noiseless
    (rate 0) visits count, so the control measures the spy and victim alone,
    not the noise generator's own swaps. None if no such visit exists.
    """
    names = [name for name, levels in levels_of.items() if levels == want]
    if not names:
        return None
    rates = np.array(dataset.rates)
    mask = np.array([label in names for label in dataset.labels]) & (rates == 0)
    if not mask.any():
        return None
    return float(dataset.traces[mask].sum(axis=1).mean())


def validity(
    config: FingerprintConfig, dataset: Dataset, acc: float
) -> Dict[str, Any]:
    """Runs the attack-validity check; returns each test and an overall pass.

    The four conditions a channel result must meet here, measured on the
    noiseless control visits:
      - aligned: every trace is "trace_len" windows long;
      - self_trigger_quiet: with the victim idle and no noise, the spy's own
        self-trigger rate is small (< SELF_TRIGGER_MAX_PER_WINDOW per window),
        so what it counts for a real victim is the victim's swaps;
      - victim_triggers: an all-sustained victim produces clearly more spy
        swaps than idle (the defense fires, and the spy sees it);
      - beats_chance: the classifier does better than guessing.
    """
    levels_of = dict(config.profiles)
    idle = _clean_mean_total(dataset, levels_of, "0" * config.trace_len)
    busy = _clean_mean_total(dataset, levels_of, "2" * config.trace_len)
    aligned = bool(dataset.traces.size) and all(
        len(row) == config.trace_len for row in dataset.traces
    )
    quiet = (
        None
        if idle is None
        else idle / config.trace_len <= SELF_TRIGGER_MAX_PER_WINDOW
    )
    checks: Dict[str, Any] = {
        "aligned": aligned,
        "clean_idle_swaps": idle,
        "clean_busy_swaps": busy,
        "self_trigger_quiet": quiet,
        "victim_triggers": (
            None if (idle is None or busy is None) else busy > idle + 1.0
        ),
        "accuracy": acc,
        "beats_chance": acc > 1.0 / max(1, len(config.profiles)),
    }
    decided = [
        v for k, v in checks.items() if isinstance(v, bool) and k != "aligned"
    ]
    checks["ok"] = checks["aligned"] and all(decided)
    return checks


def plot_confusion(
    matrix: np.ndarray, classes: Sequence[str], out_path: str
) -> None:
    """Draws the confusion matrix to "out_path"."""
    fig, ax = plt.subplots(figsize=(1.4 + 0.7 * len(classes),) * 2)
    sns.heatmap(
        matrix,
        annot=True,
        fmt="d",
        cmap="Blues",
        xticklabels=list(classes),
        yticklabels=list(classes),
        cbar=False,
        square=True,
        ax=ax,
    )
    ax.set_xlabel("predicted website")
    ax.set_ylabel("true website")
    ax.set_title("RRS fingerprinting: nearest-neighbour confusion")
    fig.tight_layout()
    fig.savefig(out_path)
    plt.close(fig)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Classifies a finished batch and writes its figure; returns the status."""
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
    dataset = load_dataset(config, batch)
    if not dataset.labels:
        print(f"no finished visits in {batch}", file=sys.stderr)
        return 1

    predictions = classify_leave_one_out(dataset)
    acc = accuracy(dataset.labels, predictions)
    matrix = confusion_matrix(dataset.labels, predictions, dataset.classes)
    checks = validity(config, dataset, acc)

    out_path = str(batch / "figure.pdf")
    plot_confusion(matrix, dataset.classes, out_path)

    print(f"visits: {len(dataset.labels)}  profiles: {len(dataset.classes)}")
    print(f"accuracy: {acc:.3f}  (chance {1.0 / len(dataset.classes):.3f})")
    print(f"validity: {'PASS' if checks['ok'] else 'FAIL'} {checks}")
    print(f"figure -> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
