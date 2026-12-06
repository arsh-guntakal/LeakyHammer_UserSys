"""The website-fingerprinting experiment."""

from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np
import pytest

from leakyhammer import results, sim
from leakyhammer.defenses import Variant
from leakyhammer.experiments.fingerprint import main as fp
from leakyhammer.experiments.fingerprint import plot as fpplot
from leakyhammer.experiments.fingerprint import run as fprun


def _fake_run(log_text: str) -> Callable[..., Path]:
    """Returns a stand-in for "Simulation.run" that writes "log_text"."""

    def run(self: sim.Simulation, timeout: Optional[float] = None) -> Path:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.log_path.write_text(log_text)
        return self.log_path

    return run


def _config(**kw: Any) -> fp.FingerprintConfig:
    """Builds a small in-memory config for the classifier/validity tests."""
    defaults: Any = dict(
        name="t",
        variant=Variant("rrs"),
        trace_len=3,
        profiles=(("idle", "000"), ("busy", "222"), ("news", "012")),
        noise_rates=(0, 263),
    )
    defaults.update(kw)
    return fp.FingerprintConfig(**defaults)


@pytest.mark.unit
def test_parse_trace_reads_the_spy_line(tmp_path: Path) -> None:
    """The per-window counts come from the spy's own log line."""
    log = tmp_path / "sim.log"
    log.write_text("[SPY] Timeout: 19500\n[SPY] trace: 0 2 1 0 3\n")
    assert fp.parse_trace(log) == [0, 2, 1, 0, 3]


@pytest.mark.unit
def test_parse_trace_raises_without_a_trace_line(tmp_path: Path) -> None:
    """A log with no spy trace is an error, not an empty result."""
    log = tmp_path / "sim.log"
    log.write_text("[VICTIM] crashed\n")
    with pytest.raises(ValueError):
        fp.parse_trace(log)


@pytest.mark.unit
def test_load_config_rejects_a_mismatched_profile_length() -> None:
    """Every profile must be exactly trace_len windows long."""
    with pytest.raises(ValueError):
        fp.load_config(_write_config(trace_len=3, idle="0000"))


@pytest.mark.unit
def test_load_config_rejects_a_bad_level() -> None:
    """Levels outside 0-2 are refused."""
    with pytest.raises(ValueError):
        fp.load_config(_write_config(trace_len=3, idle="039"))


def _write_config(trace_len: int, idle: str) -> Path:
    """Writes a throwaway config file and returns its path."""
    import tempfile

    text = (
        "variant: {defense: rrs}\n"
        f"trace_len: {trace_len}\n"
        f"profiles: {{idle: '{idle}', busy: '222'}}\n"
        "noise_rates: [0]\n"
    )
    path = Path(tempfile.mkstemp(suffix=".yaml")[1])
    path.write_text(text)
    return path


@pytest.mark.unit
def test_trials_are_profiles_times_noise_rates() -> None:
    """One visit per (profile, noise rate)."""
    config = _config()
    assert len(fp.trials(config)) == 3 * 2
    ids = {t.id for t in fp.trials(config)}
    assert "idle_r0" in ids and "news_r263" in ids


@pytest.mark.unit
def test_classifier_separates_distinct_traces() -> None:
    """Well-separated per-profile traces classify perfectly leave-one-out."""
    dataset = fpplot.Dataset(
        labels=["idle", "idle", "busy", "busy"],
        traces=np.array([[0, 0, 0], [0, 1, 0], [9, 8, 9], [8, 9, 8]], float),
        classes=["idle", "busy"],
        rates=[0, 0, 0, 0],
    )
    predictions = fpplot.classify_leave_one_out(dataset)
    assert fpplot.accuracy(dataset.labels, predictions) == 1.0
    matrix = fpplot.confusion_matrix(
        dataset.labels, predictions, dataset.classes
    )
    assert matrix.tolist() == [[2, 0], [0, 2]]


@pytest.mark.unit
def test_validity_passes_a_separable_batch() -> None:
    """Controls present, spy quiet when idle, loud when busy, beats chance."""
    dataset = fpplot.Dataset(
        labels=["idle", "idle", "busy", "busy"],
        traces=np.array([[0, 0, 0], [0, 0, 0], [3, 4, 3], [4, 3, 4]], float),
        classes=["idle", "busy"],
        rates=[0, 0, 0, 0],
    )
    config = _config(trace_len=3, profiles=(("idle", "000"), ("busy", "222")))
    checks = fpplot.validity(config, dataset, acc=1.0)
    assert checks["self_trigger_quiet"] is True
    assert checks["victim_triggers"] is True
    assert checks["beats_chance"] is True
    assert checks["ok"] is True


@pytest.mark.unit
def test_validity_fails_a_noisy_spy() -> None:
    """An idle victim that still lights the spy up fails self_trigger_quiet."""
    dataset = fpplot.Dataset(
        labels=["idle", "busy"],
        traces=np.array([[5, 6, 5], [6, 5, 6]], float),
        classes=["idle", "busy"],
        rates=[0, 0],
    )
    config = _config(trace_len=3, profiles=(("idle", "000"), ("busy", "222")))
    checks = fpplot.validity(config, dataset, acc=1.0)
    assert checks["self_trigger_quiet"] is False
    assert checks["ok"] is False


@pytest.mark.unit
def test_crashed_simulation_is_recorded_as_failed(
    results_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gem5 crash is stored with its error, not raised."""

    def crash(self: sim.Simulation, timeout: Optional[float] = None) -> Path:
        raise RuntimeError("gem5 exited with status 1")

    monkeypatch.setattr(sim.Simulation, "run", crash)
    batch = results.batch_dir(fp.EXPERIMENT, "t")
    trial = fp.Trial(Variant("rrs"), "news", "012", 0, 3)
    record = fp.run_trial(trial, batch)
    assert record["status"] == "failed" and "status 1" in record["error"]


@pytest.mark.unit
def test_finished_simulation_stores_the_trace(
    results_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run whose spy printed a trace is stored ok with that trace."""
    monkeypatch.setattr(
        sim.Simulation, "run", _fake_run("[SPY] trace: 0 1 2\n")
    )
    batch = results.batch_dir(fp.EXPERIMENT, "t")
    trial = fp.Trial(Variant("rrs"), "news", "012", 0, 3)
    record = fp.run_trial(trial, batch)
    assert record["status"] == "ok" and record["trace"] == [0, 1, 2]


@pytest.mark.unit
@pytest.mark.parametrize("module", [fprun, fpplot])
def test_run_and_plot_require_a_config(module: Any) -> None:
    """run.py and plot.py refuse to start without --config."""
    with pytest.raises(SystemExit):
        module.main([])


@pytest.mark.experiment
@pytest.mark.slow
def test_idle_is_quiet_and_busy_triggers_end_to_end(
    results_root: Path, require_simulator: None
) -> None:
    """Under gem5, an idle victim leaves the spy quiet and a busy one does not.

    This is the correctness claim behind every fingerprinting result: the spy
    is reading the victim's swaps, not its own probing (idle stays near
    silent), and a hammering victim produces swaps the spy can see. If this
    holds, the per-window counts carry the victim's signature.
    """
    batch = results.batch_dir(fp.EXPERIMENT, "e2e")
    idle = fp.run_trial(fp.Trial(Variant("rrs"), "idle", "0000", 0, 4), batch)
    busy = fp.run_trial(fp.Trial(Variant("rrs"), "busy", "2222", 0, 4), batch)
    assert idle["status"] == "ok", idle["error"]
    assert busy["status"] == "ok", busy["error"]
    assert sum(idle["trace"]) <= 1
    assert sum(busy["trace"]) > sum(idle["trace"])
