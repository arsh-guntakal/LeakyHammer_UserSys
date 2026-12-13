"""The fidelity experiment: hammer and protocol trials, and their figures."""

import dataclasses
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pytest
import yaml

from leakyhammer import metrics, results, sim
from leakyhammer.experiments.fidelity import main as fidelity
from leakyhammer.experiments.fidelity import plot as fidelityplot
from leakyhammer.experiments.fidelity import run as fidelityrun

TIMINGS = "[Ramulator::DDR5-VRR] nRFM1: 560\n"
"""The one start-up timing the protocol replay needs."""


def _fake_run(log_text: str) -> Callable[..., Path]:
    """Returns a stand-in for "Simulation.run" that writes "log_text"."""

    def run(self: sim.Simulation, timeout: Optional[float] = None) -> Path:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.log_path.write_text(log_text)
        return self.log_path

    return run


_TRACKED = fidelity.load_config("prac")


def _row_lines(acts: int = 6) -> str:
    """Returns timestamped lines of two rows activated in turn, then reset."""
    lines = [
        f"[PRAC] [3] [ACT] Row: {1000 + i % 2} Act: {i // 2 + 1} Clk: {100 + i}"
        for i in range(acts)
    ]
    lines += [
        "[PRAC] [3] [RFM] Row: 1000 Act: 3 Clk: 200",
        "[PRAC] [3] [RFM] Row: 1001 Act: 3 Clk: 760",
    ]
    return "\n".join(lines) + "\n"


def _small_config(rows: Any = (2, 16)) -> fidelity.FidelityConfig:
    """Returns the PRAC config with a short hammer."""
    return dataclasses.replace(_TRACKED, rows=tuple(rows), accesses=1000)


def _checks(log: str, tmp_path: Path) -> Dict[str, Any]:
    """Returns the protocol checks of a log, by property name."""
    path = tmp_path / "sim.log"
    path.write_text(TIMINGS + log)
    trace = metrics.parse_abo_trace(path)
    checks = fidelity.check_back_offs(trace, {"nRFM1": 560}, 128)
    return {c["property"]: c for c in checks}


@pytest.mark.unit
def test_the_tracked_config_loads_and_bounds_the_peak() -> None:
    """The PRAC config's bound is the threshold plus the spec's ABO_ACT."""
    config = fidelity.load_config("prac")
    assert config.bound == config.threshold + fidelity.ABO_ACT_MAX
    # No row can get more activations than one core makes accesses.
    assert config.off_threshold > config.accesses


@pytest.mark.unit
def test_a_config_with_a_missing_or_unknown_key_is_refused(
    tmp_path: Path,
) -> None:
    """A misspelled option fails instead of falling back to something."""
    raw = yaml.safe_load(
        (fidelity.CONFIG_DIR / "prac.yaml").read_text(encoding="utf-8")
    )
    missing = {k: v for k, v in raw.items() if k != "bound_slack"}
    path = tmp_path / "missing.yaml"
    path.write_text(yaml.safe_dump(missing))
    with pytest.raises(ValueError, match="missing key"):
        fidelity.load_config(path)
    path.write_text(yaml.safe_dump({**raw, "treshold": 1}))
    with pytest.raises(ValueError, match="unknown key"):
        fidelity.load_config(path)


@pytest.mark.unit
def test_a_protocol_that_holds_passes_every_check(
    tmp_path: Path, prac_abo_log: Callable[..., str]
) -> None:
    """A back-off with the specified window, recovery and delay passes."""
    checks = _checks(prac_abo_log(window_acts=1, mitigations=256), tmp_path)
    assert len(checks) == 8
    assert all(c["passed"] == c["total"] for c in checks.values())


@pytest.mark.unit
@pytest.mark.parametrize(
    ("arguments", "failing"),
    [
        ({"window_acts": 4}, "Activations in that window"),
        ({"mitigations": 100}, "Mitigations per recovery"),
        ({"delay_acts": 3}, "Activations in the delay"),
        ({"recovery_clks": 1000}, "Recovery length"),
        ({"trigger": 90}, "First alert at the threshold"),
    ],
)
def test_a_protocol_that_is_broken_fails_the_matching_check(
    tmp_path: Path,
    prac_abo_log: Callable[..., str],
    arguments: Dict[str, int],
    failing: str,
) -> None:
    """Each deviation is caught by its own property and no other one."""
    checks = _checks(
        prac_abo_log(**{"mitigations": 256, **arguments}), tmp_path
    )
    broken = {n for n, c in checks.items() if c["passed"] != c["total"]}
    assert failing in broken
    assert "Alert to recovery" not in broken


@pytest.mark.unit
def test_a_hammer_trial_runs_the_audit_harness_with_the_threshold(
    results_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ "on" keeps the tracked threshold, "off" sets one nothing reaches."""
    commands: List[List[str]] = []
    fake = _fake_run("      prac_peak_count: 129\n")

    def run(self: sim.Simulation, timeout: Optional[float] = None) -> Path:
        commands.append(self.command)
        return fake(self, timeout)

    monkeypatch.setattr(sim.Simulation, "run", run)
    config = _small_config()
    batch = results.batch_dir("fidelity", "t")
    on = fidelity.run_hammer(config, "on", 16, batch)
    off = fidelity.run_hammer(config, "off", 16, batch)
    assert (on["status"], on["peak"]) == ("ok", 129)
    assert on["params"]["abo_threshold"] == config.threshold
    assert off["params"]["abo_threshold"] == config.off_threshold
    assert on["provenance"]["guest_command"] == "./audit_hammer"
    assert "--options=16 1000 1 2" in commands[0]
    assert "--num-cpu=2" in commands[0]
    plugin = yaml.safe_load(
        (batch / on["trial"] / "ramulator.yaml").read_text()
    )
    (prac,) = [
        p["ControllerPlugin"]
        for p in plugin["MemorySystem"]["BHDRAMController"]["plugins"]
        if p["ControllerPlugin"]["impl"] == "PRAC"
    ]
    assert prac["abo_threshold"] == config.threshold


@pytest.mark.unit
def test_a_log_without_the_counter_is_a_failed_trial(
    results_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run that printed no statistic is stored as failed, not as zero."""
    monkeypatch.setattr(sim.Simulation, "run", _fake_run("nothing\n"))
    batch = results.batch_dir("fidelity", "t")
    record = fidelity.run_hammer(_small_config(), "on", 2, batch)
    assert record["status"] == "failed" and "no counter" in record["error"]


@pytest.mark.unit
def test_a_crashed_simulation_is_recorded_as_failed(
    results_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gem5 crash is stored with its error, not raised."""

    def crash(self: sim.Simulation, timeout: Optional[float] = None) -> Path:
        raise RuntimeError("gem5 exited with status 1")

    monkeypatch.setattr(sim.Simulation, "run", crash)
    batch = results.batch_dir("fidelity", "t")
    record = fidelity.run_protocol(_small_config(), batch)
    assert record["status"] == "failed" and "status 1" in record["error"]


@pytest.mark.unit
def test_a_run_without_a_back_off_checks_nothing_and_fails(
    results_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No complete back-off must not read as "every property held"."""
    monkeypatch.setattr(sim.Simulation, "run", _fake_run(TIMINGS))
    batch = results.batch_dir("fidelity", "t")
    record = fidelity.run_protocol(_small_config(), batch)
    assert record["status"] == "failed" and "no complete" in record["error"]


@pytest.fixture
def finished_batch(
    results_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    prac_abo_log: Callable[..., str],
) -> Path:
    """Runs every trial of a small config against a fake simulator."""
    log = TIMINGS + _row_lines() + prac_abo_log(window_acts=1, mitigations=256)
    monkeypatch.setattr(
        sim.Simulation, "run", _fake_run(log + "  prac_peak_count: 129\n")
    )
    monkeypatch.setattr(
        fidelityplot, "load_config", lambda config: _small_config()
    )
    batch = results.batch_dir("fidelity", "t")
    for call in fidelityrun.jobs(_small_config(), batch, False):
        assert call()["status"] == "ok"
    return batch


@pytest.mark.unit
def test_row_events_are_read_with_their_clocks(tmp_path: Path) -> None:
    """Activations and mitigations come back in order with bank, row, clock."""
    log = tmp_path / "sim.log"
    log.write_text(
        "noise\n" + _row_lines(2) + "[PRAC] [3] [ACT] Row: 5 Act: 1\n"
    )
    events = metrics.parse_row_events(log)
    assert [(e.kind, e.row, e.count, e.clk) for e in events] == [
        ("ACT", 1000, 1, 100),
        ("ACT", 1001, 1, 101),
        ("RFM", 1000, 3, 200),
        ("RFM", 1001, 3, 760),
    ]
    assert {e.bank for e in events} == {3}


@pytest.mark.unit
def test_a_timeline_trial_keeps_the_hammered_rows_and_the_back_offs(
    results_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    prac_abo_log: Callable[..., str],
) -> None:
    """Only the two busiest rows of their bank are stored, with the alert."""
    other = "[PRAC] [9] [ACT] Row: 7 Act: 1 Clk: 50\n"
    log = (
        TIMINGS
        + other
        + _row_lines()
        + prac_abo_log(window_acts=1, mitigations=256)
    )
    monkeypatch.setattr(sim.Simulation, "run", _fake_run(log))
    batch = results.batch_dir("fidelity", "t")
    record = fidelity.run_timeline(_small_config(), batch)
    assert record["status"] == "ok", record["error"]
    assert (record["bank"], record["rows"]) == (3, [1000, 1001])
    assert {e[1] for e in record["events"]} == {1000, 1001}
    assert len(record["episodes"]) == 1


@pytest.mark.unit
def test_a_timeline_without_timestamps_is_a_failed_trial(
    results_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A log from a plugin that does not print clocks is not drawn blind."""
    monkeypatch.setattr(
        sim.Simulation,
        "run",
        _fake_run(TIMINGS + "[PRAC] [3] [ACT] Row: 1000 Act: 1\n"),
    )
    batch = results.batch_dir("fidelity", "t")
    record = fidelity.run_timeline(_small_config(), batch)
    assert record["status"] == "failed" and "timestamp" in record["error"]


@pytest.mark.unit
def test_both_figures_and_their_tables_are_drawn(
    finished_batch: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A finished batch becomes two figures and two CSVs."""
    assert fidelityplot.main(["--config", "prac", "--batch", "t"]) == 0
    analysis = finished_batch / "analysis"
    for name in ("hammer.pdf", "protocol.pdf", "prac-timeline.pdf"):
        assert (analysis / name).stat().st_size > 1000
    assert "rows" in (analysis / "hammer.csv").read_text()
    assert "Held" not in (analysis / "protocol.csv").read_text()
    assert "8/8" not in capsys.readouterr().out


@pytest.mark.unit
def test_plotting_refuses_a_failed_or_missing_trial(
    finished_batch: Path,
) -> None:
    """Nothing is drawn from a batch with a failure in it."""
    config = _small_config()
    record = results.load_record(finished_batch / "hammer_on_rows2")
    assert record is not None
    results.save_record(
        finished_batch / "hammer_on_rows2",
        {**record, "status": "failed", "error": "boom"},
    )
    with pytest.raises(RuntimeError, match="boom"):
        fidelityplot.load_records(config, finished_batch)
    results.save_record(finished_batch / "hammer_on_rows2", record)
    (finished_batch / "protocol" / "result.json").unlink()
    with pytest.raises(FileNotFoundError):
        fidelityplot.load_records(config, finished_batch)


@pytest.mark.unit
def test_trial_names_cover_each_variant_of_each_row_count() -> None:
    """Every row count has an off and an on trial, and one protocol trial."""
    names: List[str] = fidelity.trial_names(_small_config((2, 16)))
    assert names == [
        "hammer_off_rows2",
        "hammer_on_rows2",
        "hammer_off_rows16",
        "hammer_on_rows16",
        "protocol",
        "timeline",
    ]


@pytest.mark.unit
@pytest.mark.parametrize("module", [fidelityrun, fidelityplot])
def test_run_and_plot_require_a_config(module: Any) -> None:
    """run.py and plot.py refuse to start without --config."""
    with pytest.raises(SystemExit):
        module.main([])


@pytest.mark.experiment
@pytest.mark.slow
def test_prac_is_held_to_its_bound_and_follows_its_protocol(
    results_root: Path, require_simulator: None
) -> None:
    """Under gem5, the hammer stays within the bound only with PRAC on.

    The bound is only evidence when the same hammer exceeds it with PRAC off,
    and the protocol check is only evidence when it saw back-offs at all.
    """
    config = _small_config((2,))
    config = dataclasses.replace(config, accesses=20000)
    batch = results.batch_dir("fidelity", "e2e")
    on = fidelity.run_hammer(config, "on", 2, batch)
    off = fidelity.run_hammer(config, "off", 2, batch)
    protocol = fidelity.run_protocol(config, batch)
    for record in (on, off, protocol):
        assert record["status"] == "ok", record["error"]
    assert on["peak"] <= config.bound
    assert off["peak"] > config.bound
    assert len(protocol["episodes"]) > 1
    assert all(c["passed"] == c["total"] for c in protocol["checks"])


def _tb_rfm_log() -> str:
    """Returns a TPRAC timeline log: five rows, one reset per window."""
    lines = [
        "[TPRAC] window: 6070 ns = 9712 clk, first RFM at clk 9152",
        "[Ramulator::DDR5-VRR] nRFM1: 560",
    ]
    rows = [1000 + 2 * i for i in range(5)]
    clk = 100
    for window in range(6):
        for i in range(10):
            row = rows[i % 5]
            lines.append(
                f"[PRAC] [3] [ACT] Row: {row} Act: {i // 5 + 1} Clk: {clk}"
            )
            clk += 100
        lines.append(
            f"[PRAC] [3] [RFM] Row: {rows[window % 5]} Act: 2 Clk: {clk}"
        )
        clk += 700
    lines += ["      prac_num_recovery: 0", "      tprac_num_tb_rfm: 12"]
    return "\n".join(lines) + "\n"


@pytest.mark.unit
def test_the_tprac_config_has_a_timeline_and_nothing_else() -> None:
    """The TPRAC config runs one trial: a timeline with a timer, no replay."""
    config = fidelity.load_config("tprac")
    assert config.timeline_kind == "tb_rfm"
    assert fidelity.trial_names(config) == [fidelity.TIMELINE_TRIAL]
    assert dict(config.timeline_overrides) == {"TPRAC.tb_rfm_window_ns": 6070}


@pytest.mark.unit
def test_a_tb_rfm_timeline_keeps_the_resets_and_the_window(
    results_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record holds each row's resets, the window and no alert."""
    seen: Dict[str, Any] = {}

    def run(self: sim.Simulation, timeout: Optional[float] = None) -> Path:
        seen["command"] = " ".join(self.command)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.log_path.write_text(_tb_rfm_log())
        return self.log_path

    monkeypatch.setattr(sim.Simulation, "run", run)
    config = fidelity.load_config("tprac")
    record = fidelity.run_timeline(config, results.batch_dir("fidelity", "tp"))
    assert record["status"] == "ok", record["error"]
    assert record["kind"] == "tb_rfm"
    assert (record["window_ns"], record["alerts"]) == (6070, 0)
    assert [e[1] for e in record["events"] if e[0] == "RFM"] == [
        1000,
        1002,
        1004,
        1006,
        1008,
        1000,
    ]
    config_text = (
        results.batch_dir("fidelity", "tp") / "timeline" / "ramulator.yaml"
    ).read_text(encoding="utf-8")
    assert "tb_rfm_window_ns: 6070" in config_text


@pytest.mark.unit
def test_a_tb_rfm_timeline_is_drawn(
    results_root: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The periodic-RFM figure is written from a stored record."""
    monkeypatch.setattr(sim.Simulation, "run", _fake_run(_tb_rfm_log()))
    config = fidelity.load_config("tprac")
    record = fidelity.run_timeline(config, results.batch_dir("fidelity", "tpd"))
    out = tmp_path / "tprac-timeline.pdf"
    fidelityplot.plot_timeline(config, record, out)
    assert out.stat().st_size > 0
