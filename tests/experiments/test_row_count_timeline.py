"""The row-count-timeline experiment: trials, series and figure."""

from pathlib import Path
from typing import Any, Dict, Optional

import pytest

from leakyhammer import metrics, paths, results, sim
from leakyhammer.experiments.row_count_timeline import main as rct
from leakyhammer.experiments.row_count_timeline import plot as rctplot

_TRACKED = rct.load_config("dream_r")


def _log(peaks: Optional[Dict[int, int]] = None, count: int = 20) -> str:
    """Returns a log of "count" samples, 8,000 clocks (5 us) apart."""
    peaks = peaks or {}
    lines = [
        f"[Ramulator::DREAMR] MAXROW clk={8000 * (i + 1)} "
        f"cur={peaks.get(i, 0)} peak={peaks.get(i, 0)}"
        for i in range(count)
    ]
    return "\n".join(lines) + "\n"


def _fake_run(text: str, seen: Optional[Dict[str, Any]] = None) -> Any:
    """Returns a stand-in for "Simulation.run" that writes "text"."""

    def run(self: sim.Simulation, timeout: Optional[float] = None) -> Path:
        if seen is not None:
            seen["command"] = " ".join(self.command)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.log_path.write_text(text)
        return self.log_path

    return run


@pytest.mark.unit
def test_samples_are_read_in_order(tmp_path: Path) -> None:
    """Each sample gives its clock, current highest count and interval peak."""
    log = tmp_path / "sim.log"
    log.write_text(
        "noise\n[Ramulator::DREAMR] MAXROW clk=100 cur=3 peak=5\n"
        "[Ramulator::DREAMR] MAXROW clk=200 cur=4 peak=4\n"
    )
    assert metrics.parse_max_row_trace(log) == [(100, 3, 5), (200, 4, 4)]


@pytest.mark.unit
def test_a_log_without_samples_is_an_error(tmp_path: Path) -> None:
    """A run that never traced must not give an empty, flat-looking series."""
    log = tmp_path / "sim.log"
    log.write_text("gem5 crashed\n")
    with pytest.raises(ValueError, match="no row-count samples"):
        metrics.parse_max_row_trace(log)


@pytest.mark.unit
def test_a_hammer_trial_turns_the_trace_on_and_hammers_from_one_thread(
    results_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run has one CPU, N rows, and the trace and window parameters."""
    seen: Dict[str, Any] = {}
    monkeypatch.setattr(sim.Simulation, "run", _fake_run(_log({5: 7}), seen))
    batch = results.batch_dir("row_count_timeline", "h")
    record = rct.run_hammer(_TRACKED, 16, batch)
    assert record["status"] == "ok", record["error"]
    assert "--num-cpu=1" in seen["command"]
    assert f"16 {_TRACKED.accesses} {_TRACKED.stride} 1" in seen["command"]
    config_text = (batch / "hammer_rows16" / "ramulator.yaml").read_text(
        encoding="utf-8"
    )
    assert f"audit_trace_ns: {_TRACKED.trace_ns}" in config_text
    assert f"audit_window_ns: {_TRACKED.window_ns}" in config_text
    assert record["peak"][5] == 7


@pytest.mark.unit
def test_the_dream_c_trace_is_read_and_its_threshold_is_overridden(
    results_root: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """DREAM-C's plugin prints its own tag; the config sets 512 and 8."""
    config = rct.load_config("dream_c")
    log = tmp_path / "sim.log"
    log.write_text("[Ramulator::DREAM] MAXROW clk=8000 cur=2 peak=9\n")
    assert metrics.parse_max_row_trace(log) == [(8000, 2, 9)]
    monkeypatch.setattr(sim.Simulation, "run", _fake_run(_log()))
    batch = results.batch_dir("row_count_timeline", "c")
    record = rct.run_hammer(config, 2, batch)
    assert record["status"] == "ok", record["error"]
    text = (batch / "hammer_rows2" / "ramulator.yaml").read_text(
        encoding="utf-8"
    )
    assert "threshold: 512" in text and "vertical_sharing: 8" in text
    assert "audit_trace_ns" in text and "audit_window_ns" not in text


@pytest.mark.unit
def test_a_spec_trial_runs_from_a_private_copy_of_the_staged_program(
    results_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The program's directory is copied, run, and removed afterwards."""
    staged = tmp_path / "spec" / _TRACKED.benchmark
    staged.mkdir(parents=True)
    (staged / _TRACKED.benchmark).write_text("binary")
    (staged / "args.txt").write_text("input.in\n")
    monkeypatch.setattr(paths, "SPEC_BIN_DIR", tmp_path / "spec")
    seen: Dict[str, Any] = {}
    monkeypatch.setattr(sim.Simulation, "run", _fake_run(_log(), seen))
    batch = results.batch_dir("row_count_timeline", "s")
    record = rct.run_spec(_TRACKED, batch)
    assert record["status"] == "ok", record["error"]
    assert f"--maxinsts={_TRACKED.max_insts}" in seen["command"]
    assert not (batch / "work" / _TRACKED.benchmark).exists()


@pytest.mark.unit
def test_a_run_that_printed_nothing_is_a_failed_trial(
    results_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run without the trace is recorded as failed, not drawn."""
    monkeypatch.setattr(sim.Simulation, "run", _fake_run("nothing\n"))
    record = rct.run_hammer(
        _TRACKED, 2, results.batch_dir("row_count_timeline", "f")
    )
    assert record["status"] == "failed"
    assert "no row-count samples" in record["error"]


@pytest.mark.unit
def test_the_series_starts_at_the_first_activation(
    results_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Time is zero at the first sample with a count, in milliseconds."""
    monkeypatch.setattr(
        sim.Simulation, "run", _fake_run(_log({3: 1, 4: 2, 5: 4}))
    )
    record = rct.run_hammer(
        _TRACKED, 2, results.batch_dir("row_count_timeline", "x")
    )
    times, peaks = rctplot.series_ms(record)
    assert times[0] == 0
    assert peaks[:3] == [1, 2, 4]
    assert times[1] == pytest.approx(8000 * 0.625 / 1e6)


@pytest.mark.unit
def test_the_figure_and_table_are_drawn_from_five_runs(
    results_root: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Every trial is stored, then one figure and a summary are written."""
    staged = tmp_path / "spec" / _TRACKED.benchmark
    staged.mkdir(parents=True)
    (staged / _TRACKED.benchmark).write_text("binary")
    (staged / "args.txt").write_text("input.in\n")
    monkeypatch.setattr(paths, "SPEC_BIN_DIR", tmp_path / "spec")
    monkeypatch.setattr(sim.Simulation, "run", _fake_run(_log({2: 9, 9: 30})))
    batch = results.batch_dir("row_count_timeline", "t")
    rct.run_spec(_TRACKED, batch)
    for rows in _TRACKED.rows:
        rct.run_hammer(_TRACKED, rows, batch)
    monkeypatch.setattr(rctplot, "load_config", lambda *_: _TRACKED)
    assert rctplot.main(["--config", "dream_r", "--batch", "t"]) == 0
    out = batch / "analysis"
    assert (out / "dream_r-row-counts.pdf").stat().st_size > 0
    assert "highest_count" in (out / "summary.csv").read_text(encoding="utf-8")


@pytest.mark.unit
def test_a_missing_trial_stops_the_plot(results_root: Path) -> None:
    """No figure is drawn from a batch that lacks a trial."""
    with pytest.raises(FileNotFoundError):
        rctplot.load_records(
            _TRACKED, results.batch_dir("row_count_timeline", "none")
        )
