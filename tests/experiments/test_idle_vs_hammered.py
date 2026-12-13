"""The idle-vs-hammered experiment: probe trials, their table and figure."""

import dataclasses
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import matplotlib.figure
import pytest

from leakyhammer import metrics, results, sim
from leakyhammer.experiments.idle_vs_hammered import main as ivh
from leakyhammer.experiments.idle_vs_hammered import plot as ivhplot

_TRACKED = ivh.load_config("default")


def _config(accesses: int = 50) -> ivh.ProbeConfig:
    """Returns the tracked config with a short probe."""
    return ivh.ProbeConfig(
        "t",
        accesses,
        _TRACKED.probe_rows,
        _TRACKED.hammer_rows,
        _TRACKED.stride,
        _TRACKED.defenses,
        _TRACKED.figure,
        _TRACKED.panel_inches,
    )


def _probe_log(
    count: int = 50,
    spikes: Optional[Dict[int, int]] = None,
    counters: str = "",
) -> str:
    """Returns a probe's log: 130 ns accesses with "spikes" (index: ns)."""
    spikes = spikes or {}
    lines = [f"[LAT] {spikes.get(i, 130)}" for i in range(count)]
    return "\n".join(lines) + "\n" + counters


def _fake_run(
    log_text: str, seen: Optional[Dict[str, Any]] = None
) -> Callable[..., Path]:
    """Returns a stand-in for "Simulation.run" that writes "log_text"."""

    def run(self: sim.Simulation, timeout: Optional[float] = None) -> Path:
        if seen is not None:
            seen["command"] = self.command
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.log_path.write_text(log_text)
        return self.log_path

    return run


@pytest.mark.unit
def test_latencies_are_read_in_order(tmp_path: Path) -> None:
    """Every "[LAT]" line comes back, in order, and other lines are ignored."""
    log = tmp_path / "sim.log"
    log.write_text("noise\n[LAT] 130\n[LAT] 1500\nmore [LAT] 7\n[LAT] 131\n")
    assert metrics.parse_probe_latencies(log) == [130, 1500, 131]


@pytest.mark.unit
def test_a_log_without_latencies_is_an_error(tmp_path: Path) -> None:
    """A crashed run must not yield an empty trace that looks like silence."""
    log = tmp_path / "sim.log"
    log.write_text("gem5 crashed\n")
    with pytest.raises(ValueError, match="no probe latencies"):
        metrics.parse_probe_latencies(log)


@pytest.mark.unit
def test_hammered_and_idle_trials_differ_only_in_the_hammer(
    results_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The idle run starts the same two-CPU program with zero hammer rows."""
    commands = {}
    for kind in ivh.CASES:
        seen: Dict[str, Any] = {}
        monkeypatch.setattr(
            sim.Simulation, "run", _fake_run(_probe_log(), seen)
        )
        record = ivh.run_trial(
            _config(),
            _TRACKED.defenses[0],
            kind,
            results.batch_dir("idle_vs_hammered", kind),
        )
        assert record["status"] == "ok", record["error"]
        commands[kind] = " ".join(seen["command"])
    assert "--num-cpu=2" in commands["idle"]
    assert "--num-cpu=2" in commands["hammered"]
    assert "0 50 128 2" in commands["idle"]
    assert "2 50 128 2" in commands["hammered"]


@pytest.mark.unit
def test_an_overlap_trial_moves_the_probe_to_the_hammers_bank_index(
    results_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a defense with "overlap" gets the third case, probed from bank 3."""
    config = ivh.load_config("all_defenses")
    by_name = {c.name: c for c in config.defenses}
    assert by_name["dream_r"].kinds == ("idle", "hammered", "hammered_overlap")
    assert by_name["prac"].kinds == ("idle", "hammered")
    commands = {}
    for kind in by_name["dream_r"].kinds:
        seen: Dict[str, Any] = {}
        monkeypatch.setattr(
            sim.Simulation, "run", _fake_run(_probe_log(), seen)
        )
        record = ivh.run_trial(
            _config(),
            by_name["dream_r"],
            kind,
            results.batch_dir("idle_vs_hammered", "o"),
        )
        assert record["status"] == "ok", record["error"]
        commands[kind] = " ".join(seen["command"])
    # The other cases add no argument, so their guest command is unchanged.
    assert commands["hammered"].endswith("2 50 128 2")
    assert commands["hammered_overlap"].endswith("2 50 128 2 3")
    assert record["params"]["probe_bank"] == 3


@pytest.mark.unit
def test_panels_name_disjoint_and_overlap_only_where_both_exist() -> None:
    """The figure says "disjoint" only for a defense that also has "overlap"."""
    config = ivh.load_config("all_defenses")
    by_name = {c.name: c for c in config.defenses}
    assert ivhplot._kind_label(by_name["dream_r"], "hammered") == (
        "hammered, disjoint"
    )
    assert ivhplot._kind_label(by_name["dream_r"], "hammered_overlap") == (
        "hammered, overlap"
    )
    assert ivhplot._kind_label(by_name["prac"], "hammered") == "hammered"


@pytest.mark.unit
def test_the_window_override_reaches_the_tprac_run(
    results_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The paper's window is written into the config the run uses."""
    monkeypatch.setattr(sim.Simulation, "run", _fake_run(_probe_log()))
    tprac = _TRACKED.defenses[1]
    batch = results.batch_dir("idle_vs_hammered", "w")
    ivh.run_trial(_config(), tprac, "idle", batch)
    assert "tb_rfm_window_ns: 6070" in (
        batch / "tprac_idle" / "ramulator.yaml"
    ).read_text(encoding="utf-8")


@pytest.mark.unit
def test_every_defense_has_its_thresholds_for_a_rowhammer_threshold_of_1024(
    results_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each of the six defenses' parameters reach the config its run uses."""
    config = ivh.load_config("all_defenses")
    assert [c.label for c in config.defenses] == [
        "PRAC",
        "TPRAC",
        "DREAM-R",
        "DREAM-C",
        "RRS",
        "SRS",
    ]
    monkeypatch.setattr(sim.Simulation, "run", _fake_run(_probe_log()))
    batch = results.batch_dir("idle_vs_hammered", "a")
    wanted = {
        "dream": ["threshold: 512", "vertical_sharing: 8"],
        "rrs": ["rss_threshold: 170", "num_hrt_entries: 8032"],
        "srs": ["swap_threshold: 170", "num_rit_entries: 32128"],
    }
    for case in config.defenses:
        ivh.run_trial(config, case, "idle", batch)
        for text in wanted.get(case.name, []):
            written = (
                batch / f"{case.name}_idle" / "ramulator.yaml"
            ).read_text(encoding="utf-8")
            assert text in written


@pytest.mark.unit
def test_counters_are_stored_when_the_log_has_them(
    results_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Alerts and periodic RFMs are stored; counters the log lacks are not."""
    log = _probe_log(counters="      prac_num_recovery: 3\n")
    monkeypatch.setattr(sim.Simulation, "run", _fake_run(log))
    record = ivh.run_trial(
        _config(),
        _TRACKED.defenses[0],
        "hammered",
        results.batch_dir("idle_vs_hammered", "c"),
    )
    assert record["counters"] == {"prac_num_recovery": 3}


@pytest.mark.unit
def test_a_short_trace_is_a_failed_trial(
    results_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A probe that stopped early is recorded as failed, not drawn."""
    monkeypatch.setattr(sim.Simulation, "run", _fake_run(_probe_log(10)))
    record = ivh.run_trial(
        _config(),
        _TRACKED.defenses[0],
        "idle",
        results.batch_dir("idle_vs_hammered", "s"),
    )
    assert record["status"] == "failed"
    assert "10 of 50" in record["error"]


@pytest.mark.unit
def test_table_and_figure_are_drawn_from_four_traces(
    results_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The summary counts each trace's slow accesses; the figure is written."""
    batch = results.batch_dir("idle_vs_hammered", "t")
    for case in _TRACKED.defenses:
        for kind in ivh.CASES:
            spikes = (
                {5: 1500} if (case.name, kind) == ("prac", "hammered") else {}
            )
            monkeypatch.setattr(
                sim.Simulation, "run", _fake_run(_probe_log(spikes=spikes))
            )
            ivh.run_trial(_config(), case, kind, batch)
    monkeypatch.setattr(ivh, "load_config", lambda *_: _config())
    monkeypatch.setattr(ivhplot, "load_config", lambda *_: _config())
    assert ivhplot.main(["--config", "default", "--batch", "t"]) == 0
    table = ivhplot.summary_table(
        _config(), ivhplot.load_records(_config(), batch)
    )
    slow = {(r.defense, r.case): r.slow_accesses for r in table.itertuples()}
    assert slow == {
        ("PRAC", "idle"): 0,
        ("PRAC", "hammered"): 1,
        ("TPRAC", "idle"): 0,
        ("TPRAC", "hammered"): 0,
    }
    assert (
        batch / "analysis" / "prac-tprac-idle-vs-hammered.pdf"
    ).stat().st_size > 0


@pytest.mark.unit
@pytest.mark.regression
def test_a_panel_drawn_last_does_not_widen_its_own_y_axis(
    results_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tick outside the shared range once autoscaled only the last panel.

    "set_yticks" after "set_ylim" can autoscale that one axis to fit a tick
    outside the current view; with "sharey=True" that left the figure's last
    panel (always the biggest-latency one, here overlap) on a wider y range
    than the others, while they looked unchanged. Fails without calling
    "set_yticks" before "set_ylim" on every panel.
    """
    config = dataclasses.replace(
        _config(50),
        defenses=(ivh.Case("dream_r", "DREAM-R", overlap=True),),
    )
    batch = results.batch_dir("idle_vs_hammered", "t")
    for kind in (*ivh.CASES, ivh.OVERLAP):
        spikes = {5: 600} if kind == ivh.OVERLAP else {}
        monkeypatch.setattr(
            sim.Simulation, "run", _fake_run(_probe_log(spikes=spikes))
        )
        ivh.run_trial(config, config.defenses[0], kind, batch)
    records = ivhplot.load_records(config, batch)
    seen: List[Tuple[float, float]] = []

    def capture(
        self: matplotlib.figure.Figure, *args: Any, **kwargs: Any
    ) -> None:
        seen.extend(ax.get_ylim() for ax in self.axes)

    monkeypatch.setattr(matplotlib.figure.Figure, "savefig", capture)
    ivhplot.plot_traces(config, records, Path("unused.pdf"))
    assert len(set(seen)) == 1


@pytest.mark.unit
def test_a_missing_trial_stops_the_plot(results_root: Path) -> None:
    """No figure is drawn from a batch that lacks a trial."""
    with pytest.raises(FileNotFoundError):
        ivhplot.load_records(
            _config(), results.batch_dir("idle_vs_hammered", "none")
        )


@pytest.mark.slow
@pytest.mark.experiment
def test_the_probe_sees_the_alert_only_when_hammered(
    require_simulator: None, results_root: Path
) -> None:
    """Under PRAC the hammered probe sees back-off stalls; the idle one none."""
    config = dataclasses.replace(
        _config(3000), name="e2e", defenses=_TRACKED.defenses[:1]
    )
    batch = results.batch_dir("idle_vs_hammered", "e2e")
    idle = ivh.run_trial(config, config.defenses[0], "idle", batch)
    hammered = ivh.run_trial(config, config.defenses[0], "hammered", batch)
    assert idle["status"] == hammered["status"] == "ok"
    assert max(idle["latencies"]) < 1300
    assert max(hammered["latencies"]) > 1300
