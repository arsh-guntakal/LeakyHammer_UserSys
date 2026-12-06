"""The swap-latency experiment."""

from pathlib import Path
from typing import Any, Callable, Optional

import pytest

from leakyhammer import results, sim
from leakyhammer.defenses import Variant, get_defense
from leakyhammer.experiments.swap_latency import main as sl
from leakyhammer.experiments.swap_latency import plot as slplot
from leakyhammer.experiments.swap_latency import run as slrun


def _fake_run(log_text: str) -> Callable[..., Path]:
    """Returns a stand-in for "Simulation.run" that writes "log_text"."""

    def run(self: sim.Simulation, timeout: Optional[float] = None) -> Path:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.log_path.write_text(log_text)
        return self.log_path

    return run


_LOG = (
    "[Ramulator::RRS] config: hrt_entries=1\n"
    "[Ramulator::RRS] SWAP bank=0 src=1 dst=77 clk=400000\n"
    "[SPY] End of first window: 240000\n"
    "[SPY] trace: 1 0\n"
    "[SPY] window 0 0\n"
    "[SPY] window 1 40000\n"
    "[SPY] lat 0 60\n"
    "[SPY] lat 100 310\n"
    "[SPY] lat 500 2040\n"
    "[SPY] lat 2600 58\n"
)


@pytest.mark.unit
def test_parse_samples_reads_every_probe(tmp_path: Path) -> None:
    """Each "[SPY] lat" line becomes one [start, latency] pair, in order."""
    log = tmp_path / "sim.log"
    log.write_text(_LOG)
    assert sl.parse_samples(log) == [
        [0, 60],
        [100, 310],
        [500, 2040],
        [2600, 58],
    ]


@pytest.mark.unit
def test_parse_samples_raises_without_samples(tmp_path: Path) -> None:
    """A log with no probe lines is an error, not an empty recording."""
    log = tmp_path / "sim.log"
    log.write_text("[SPY] trace: 0 0\n")
    with pytest.raises(ValueError):
        sl.parse_samples(log)


@pytest.mark.unit
def test_parse_windows_and_counts(tmp_path: Path) -> None:
    """Window starts come back in index order, with the per-window counts."""
    log = tmp_path / "sim.log"
    log.write_text("[SPY] trace: 1 0\n[SPY] window 1 40000\n[SPY] window 0 0\n")
    assert sl.parse_windows(log) == [0, 40000]
    assert sl.parse_counts(log) == [1, 0]


@pytest.mark.unit
def test_window_errors_flags_disagreeing_windows() -> None:
    """A window is misread when "saw a swap" differs from "was active"."""
    record = {"params": {"levels": "0110"}, "counts": [0, 2, 0, 1]}
    assert slplot.window_errors(record) == [2, 3]


@pytest.mark.unit
def test_swaps_are_none_when_the_plugin_did_not_log(tmp_path: Path) -> None:
    """Without the plugin's debug output there is nothing to report."""
    log = tmp_path / "sim.log"
    log.write_text("[SPY] trace: 0\n")
    assert sl.parse_swaps(log) is None


@pytest.mark.unit
def test_swap_events_name_the_triggering_program() -> None:
    """Rows 0-1 are the victim's, 8-9 the spy's; times are relative to t0."""
    record = {
        "t0_ns": 1000,
        "swaps": [
            {"bank": 0, "src": 0, "dst": 5, "clk": 1600 + 3200},
            {"bank": 0, "src": 8, "dst": 6, "clk": 1600 + 6400},
        ],
    }
    events = slplot.swap_events(record)
    assert [e["owner"] for e in events] == ["victim", "spy"]
    assert events[0]["t_us"] == round((4800 * 0.625 - 1000) / 1000.0, 2)


@pytest.mark.unit
def test_dump_flag_reaches_only_the_spy(tmp_path: Path) -> None:
    """With dump_latency the spy gets a trailing 1; the victim is unchanged."""
    rrs = get_defense("rrs")
    plain = sim.fingerprint(rrs, "22", 2, tmp_path / "a")
    dumped = sim.fingerprint(rrs, "22", 2, tmp_path / "b", dump_latency=True)

    def options(s: sim.Simulation) -> str:
        (arg,) = [a for a in s.command if a.startswith("--options=")]
        return arg[len("--options=") :]

    window = rrs.txn_period_ns
    assert options(plain) == f"{window} 2 22;{window} 2"
    assert options(dumped) == f"{window} 2 22;{window} 2 1"


@pytest.mark.unit
def test_finished_simulation_stores_the_samples(
    results_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run whose spy printed probes is stored ok with those probes."""
    monkeypatch.setattr(sim.Simulation, "run", _fake_run(_LOG))
    batch = results.batch_dir(sl.EXPERIMENT, "t")
    record = sl.run_trial(sl.Trial(Variant("rrs"), "M", "10"), batch)
    assert record["status"] == "ok" and len(record["samples"]) == 4
    assert record["window_starts"] == [0, 40000]
    assert record["counts"] == [1, 0]
    assert record["t0_ns"] == 240000 - get_defense("rrs").txn_period_ns
    assert record["swaps"] == [{"bank": 0, "src": 1, "dst": 77, "clk": 400000}]


@pytest.mark.unit
def test_crashed_simulation_is_recorded_as_failed(
    results_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gem5 crash is stored with its error, not raised."""

    def crash(self: sim.Simulation, timeout: Optional[float] = None) -> Path:
        raise RuntimeError("gem5 exited with status 1")

    monkeypatch.setattr(sim.Simulation, "run", crash)
    batch = results.batch_dir(sl.EXPERIMENT, "t")
    record = sl.run_trial(sl.Trial(Variant("rrs"), "busy", "22"), batch)
    assert record["status"] == "failed" and "status 1" in record["error"]


@pytest.mark.unit
def test_summary_separates_stalls_from_other_probes() -> None:
    """Only probes above the swap floor count as stalls."""
    record = {"samples": [[0, 60], [100, 310], [500, 2040], [900, 4100]]}
    got = slplot.summary(record)
    assert got["swap_stalls"] == 2
    assert got["max_other_ns"] == 310
    assert got["max_stall_ns"] == 4100


@pytest.mark.unit
def test_figure_is_drawn(
    results_root: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Finished recordings become a non-empty figure."""
    monkeypatch.setattr(sim.Simulation, "run", _fake_run(_LOG))
    batch = results.batch_dir(sl.EXPERIMENT, "t")
    sent = sl.run_trial(sl.Trial(Variant("rrs"), "M", "10"), batch)
    idle = sl.run_trial(sl.Trial(Variant("rrs"), "idle", "00"), batch)
    out = tmp_path / "f.pdf"
    slplot.plot_latency([sent, idle], str(out))
    assert out.stat().st_size > 1000


@pytest.mark.unit
@pytest.mark.parametrize("module", [slrun, slplot])
def test_run_and_plot_require_a_config(module: Any) -> None:
    """run.py and plot.py refuse to start without --config."""
    with pytest.raises(SystemExit):
        module.main([])


@pytest.mark.experiment
@pytest.mark.slow
def test_busy_victim_stalls_the_spy_end_to_end(
    results_root: Path, require_simulator: None
) -> None:
    """Under gem5, a hammering victim shows the spy far more swap stalls.

    The figure's claim: the long stalls the spy records come from the
    victim's swaps, not from refresh or the spy's own probing, so a busy
    victim gives many more of them than an idle one.
    """
    batch = results.batch_dir(sl.EXPERIMENT, "e2e")
    busy = sl.run_trial(sl.Trial(Variant("rrs"), "busy", "2222"), batch)
    idle = sl.run_trial(sl.Trial(Variant("rrs"), "idle", "0000"), batch)
    assert busy["status"] == "ok", busy["error"]
    assert idle["status"] == "ok", idle["error"]
    busy_stalls = slplot.summary(busy)["swap_stalls"]
    idle_stalls = slplot.summary(idle)["swap_stalls"]
    assert busy_stalls > idle_stalls
