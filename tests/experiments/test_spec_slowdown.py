"""The SPEC slowdown experiment."""

import shutil
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import matplotlib.figure
import matplotlib.image
import pytest
import yaml

from leakyhammer import paths, results, sim, spec
from leakyhammer.experiments.spec_slowdown import main as slow
from leakyhammer.experiments.spec_slowdown import plot as slowplot
from leakyhammer.experiments.spec_slowdown import run as slowrun

_BENCH = slow.Benchmark("mcf_r", "inp.in 0")


def _fake_run(stats_text: str) -> Callable[..., Path]:
    """Returns a stand-in for "Simulation.run" that writes "stats_text"."""

    def run(self: sim.Simulation, timeout: Optional[float] = None) -> Path:
        (self.out_dir / "m5out").mkdir(parents=True, exist_ok=True)
        (self.out_dir / "m5out" / "stats.txt").write_text(stats_text)
        return self.log_path

    return run


@pytest.fixture
def staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A staged fake benchmark directory, in place of the SPEC binaries."""
    root = tmp_path / "spec-binaries"
    (root / "mcf_r").mkdir(parents=True)
    (root / "mcf_r" / "mcf_r").write_text("binary")
    (root / "mcf_r" / "inp.in").write_text("input")
    monkeypatch.setattr(paths, "SPEC_BIN_DIR", root)
    return root


def _records(seconds: Dict[str, float]) -> Dict[str, Dict[str, Any]]:
    """Returns ok records for mcf_r under each defense of "seconds"."""
    return {
        slow.trial_name("mcf_r", d): {"status": "ok", "sim_seconds": s}
        for d, s in seconds.items()
    }


@pytest.mark.unit
def test_default_config_compares_every_defense_with_the_baseline() -> None:
    """The shipped config has the baseline and all four defenses."""
    config = slow.load_config("default")
    assert config.defenses == (
        "baseline",
        "baseline_allbank",
        "prac",
        "rfm",
        "dream",
        "rrs",
    )
    assert all(slow.config_path(d, Path("/x")) for d in config.defenses[:1])


@pytest.mark.unit
def test_config_without_a_baseline_is_rejected(tmp_path: Path) -> None:
    """Slowdown is a ratio to the baseline, so the baseline is required."""
    path = tmp_path / "c.yaml"
    path.write_text(
        "max_insts: 1\ndefenses: [prac]\nbenchmarks: [{name: a, args: b}]\n"
    )
    with pytest.raises(ValueError, match="baseline"):
        slow.load_config(path)


@pytest.mark.unit
def test_unknown_defense_is_rejected() -> None:
    """A misspelled defense fails instead of silently dropping a bar."""
    with pytest.raises(ValueError, match="Unknown defense 'pracc'"):
        slow.check_defense("pracc")


@pytest.mark.unit
def test_allbank_control_is_dream_without_its_plugin(tmp_path: Path) -> None:
    """The control keeps DREAM-C's controller and refresh, minus the plugin."""
    control = yaml.safe_load(
        slow.config_path(slow.ALLBANK_BASELINE, tmp_path).read_text()
    )
    dream = yaml.safe_load(
        slow.DEFENSES["dream"].config_path.read_text(encoding="utf-8")
    )
    controller = control["MemorySystem"]["BHDRAMController"]
    assert "plugins" not in controller
    expected = dream["MemorySystem"]["BHDRAMController"]
    assert controller["RefreshManager"] == expected["RefreshManager"]
    assert "plugins" in expected


@pytest.mark.unit
def test_trial_records_time_and_runs_in_a_private_copy(
    results_root: Path,
    staged: Path,
    monkeypatch: pytest.MonkeyPatch,
    sim_stats: Callable[..., str],
) -> None:
    """A trial stores the simulated time; its working copy is gone after."""
    monkeypatch.setattr(
        sim.Simulation, "run", _fake_run(sim_stats(0.002, 1000))
    )
    batch = results.batch_dir("spec_slowdown", "t")
    record = slow.run_trial(_BENCH, "dream", 1000, batch)
    assert record["status"] == "ok" and record["sim_seconds"] == 0.002
    assert not (batch / "mcf_r_dream" / "work").exists()
    assert (staged / "mcf_r" / "inp.in").is_file()


@pytest.mark.unit
def test_staged_arguments_and_stdin_are_used_when_a_benchmark_has_none(
    results_root: Path,
    staged: Path,
    monkeypatch: pytest.MonkeyPatch,
    sim_stats: Callable[..., str],
) -> None:
    """A benchmark without args runs with the staged arguments and stdin."""
    (staged / "mcf_r" / spec.ARGS_FILE).write_text("inp.in 0\n")
    (staged / "mcf_r" / spec.STDIN_FILE).write_text("in.txt\n")
    commands = []

    def run(self: sim.Simulation, timeout: Optional[float] = None) -> Path:
        commands.append(self.command)
        return _fake_run(sim_stats(0.002, 1000))(self, timeout)

    monkeypatch.setattr(sim.Simulation, "run", run)
    batch = results.batch_dir("spec_slowdown", "t")
    record = slow.run_trial(slow.Benchmark("mcf_r"), "baseline", 1000, batch)
    assert record["params"]["args"] == "inp.in 0"
    assert (
        "--options=inp.in 0" in commands[0] and "--input=in.txt" in commands[0]
    )


@pytest.mark.unit
def test_program_that_stops_early_is_a_failed_trial(
    results_root: Path,
    staged: Path,
    monkeypatch: pytest.MonkeyPatch,
    sim_stats: Callable[..., str],
) -> None:
    """A run short of the cap is failed: its time is not comparable.

    A benchmark that exits at once on a missing input would otherwise report a
    tiny time and look like the fastest configuration.
    """
    monkeypatch.setattr(
        sim.Simulation, "run", _fake_run(sim_stats(1e-6, 12916))
    )
    record = slow.run_trial(
        _BENCH, "baseline", 1000000, results.batch_dir("spec_slowdown", "t")
    )
    assert (
        record["status"] == "failed" and "12916 of 1000000" in record["error"]
    )


@pytest.mark.unit
def test_crashed_simulation_is_recorded_as_failed(
    results_root: Path, staged: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gem5 crash is stored with its error, not raised."""

    def crash(self: sim.Simulation, timeout: Optional[float] = None) -> Path:
        raise RuntimeError("gem5 exited with status 1")

    monkeypatch.setattr(sim.Simulation, "run", crash)
    record = slow.run_trial(
        _BENCH, "prac", 10, results.batch_dir("spec_slowdown", "t")
    )
    assert record["status"] == "failed" and "status 1" in record["error"]


@pytest.mark.unit
def test_slowdowns_are_ratios_to_the_baseline() -> None:
    """The baseline is 1.0 and a defense is its time over the baseline's."""
    config = slow.SlowdownConfig("t", 1, ("baseline", "prac"), (_BENCH,))
    table = slowplot.slowdowns(config, _records({"baseline": 2.0, "prac": 3.0}))
    assert table["mcf_r"] == {"baseline": 1.0, "prac": 1.5}
    assert table[slowplot.MEAN] == pytest.approx({"baseline": 1.0, "prac": 1.5})


@pytest.mark.unit
def test_benchmark_with_a_failed_trial_is_left_out_whole() -> None:
    """No partial group: a missing defense drops the benchmark, not a bar."""
    config = slow.SlowdownConfig("t", 1, ("baseline", "prac"), (_BENCH,))
    records = _records({"baseline": 2.0})
    assert slowplot.slowdowns(config, records) == {}
    records[slow.trial_name("mcf_r", "prac")] = {"status": "failed"}
    assert slowplot.slowdowns(config, records) == {}


@pytest.mark.unit
def test_figure_and_table_are_written(tmp_path: Path) -> None:
    """A table of slowdowns becomes a non-empty figure and a CSV."""
    table = {
        "mcf_r": {"baseline": 1.0, "prac": 1.02},
        "geomean": {"baseline": 1.0, "prac": 1.02},
    }
    out = tmp_path / "f.pdf"
    slowplot.plot_slowdown(table, ("baseline", "prac"), str(out), 1000000)
    slowplot.write_table(table, str(tmp_path / "t.csv"))
    assert out.stat().st_size > 1000
    assert (tmp_path / "t.csv").read_text().splitlines()[
        0
    ] == "benchmark,baseline,prac"


@pytest.mark.unit
def test_slowdown_is_relative_to_the_configured_reference() -> None:
    """With a reference other than the baseline, the reference is 1.0."""
    config = slow.SlowdownConfig(
        "t", 1, ("baseline", "dream"), (_BENCH,), reference="dream"
    )
    table = slowplot.slowdowns(
        config, _records({"baseline": 3.0, "dream": 2.0})
    )
    assert table["mcf_r"] == {"baseline": 1.5, "dream": 1.0}


@pytest.mark.unit
def test_reference_must_be_one_of_the_defenses(tmp_path: Path) -> None:
    """A reference that is not run could not be divided by."""
    path = tmp_path / "c.yaml"
    path.write_text(
        "max_insts: 1\ndefenses: [baseline]\nreference: dream\n"
        "benchmarks: [{name: a}]\n"
    )
    with pytest.raises(ValueError, match="must include 'dream'"):
        slow.load_config(path)


@pytest.mark.unit
def test_spec_config_lists_every_rate_program_and_the_planned_defenses() -> (
    None
):
    """The SPEC figure has all 23 SPECrate programs and two placeholders."""
    config = slow.load_config("spec")
    assert len(config.benchmarks) == 23 and config.figure == "overview"
    assert config.defenses == (
        "baseline",
        "baseline_allbank",
        "dream",
        "prac",
        "tprac",
    )
    assert config.planned == ("dream_r", "rrs")
    assert config.matched_controls


@pytest.mark.unit
def test_overview_is_double_column_width_with_placeholders(
    tmp_path: Path,
) -> None:
    """The overview is 7.16 inches wide and draws unmeasured bars too."""
    config = slow.load_config("spec")
    table = {"mcf_r": {"baseline": 1.0, "dream": 1.02, "prac": 1.03}}
    out = tmp_path / "f.png"
    slowplot.plot_overview(table, config, str(out))
    assert out.stat().st_size > 1000
    assert slowplot.DOUBLE_COLUMN_INCHES == 7.16
    width, _ = matplotlib.image.imread(str(out)).shape[1::-1]
    assert width == pytest.approx(7.16 * 100, abs=2)


@pytest.mark.unit
def test_appendix_config_has_ten_programs_and_the_hammer_placeholders() -> None:
    """Ten programs, PRAC measured, the rest and four hammers drawn empty."""
    config = slow.load_config("appendix")
    assert len(config.benchmarks) == 10
    assert config.defenses == ("baseline", "prac")
    assert config.planned == ("tprac", "dream_r", "dream", "rrs", "srs")
    assert config.after_mean == (
        "Hammer-1",
        "Hammer-2",
        "Hammer-16",
        "Hammer-128",
    )


@pytest.mark.unit
def test_overview_puts_the_mean_before_the_after_mean_groups(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Groups run: programs, geometric mean, then the placeholder workloads."""
    config = slow.load_config("appendix")
    labels = []

    def capture(self: matplotlib.figure.Figure, *args: object) -> None:
        labels.extend(t.get_text() for t in self.axes[0].get_xticklabels())

    monkeypatch.setattr(matplotlib.figure.Figure, "savefig", capture)
    slowplot.plot_overview({}, config, str(tmp_path / "f.png"))
    assert labels[-5:] == [
        "geomean",
        "Hammer-1",
        "Hammer-2",
        "Hammer-16",
        "Hammer-128",
    ]
    assert len(labels) == 15


@pytest.mark.unit
def test_configs_sharing_a_batch_write_different_files(
    results_root: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Plotting two configs into one batch does not overwrite a figure."""
    monkeypatch.chdir(tmp_path)
    batch = results.batch_dir("spec_slowdown", "shared")
    for name in ("a", "b"):
        path = tmp_path / f"{name}.yaml"
        path.write_text(
            "max_insts: 1\ndefenses: [baseline]\nbenchmarks: [{name: mcf_r}]\n"
        )
        results.save_record(
            batch / "mcf_r_baseline", {"status": "ok", "sim_seconds": 1.0}
        )
        slowplot.main(["--config", str(path), "--batch", "shared"])
    assert (batch / "a.png").is_file() and (batch / "b.png").is_file()


@pytest.mark.unit
def test_run_skips_benchmarks_that_are_not_staged(
    results_root: Path,
    staged: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture,
    sim_stats: Callable[..., str],
) -> None:
    """A drawn-only benchmark is skipped, not recorded as a failed trial."""
    monkeypatch.setattr(sim.Simulation, "run", _fake_run(sim_stats(0.002, 10)))
    path = tmp_path / "c.yaml"
    path.write_text(
        "max_insts: 10\ndefenses: [baseline]\n"
        "benchmarks: [{name: mcf_r, args: x}, {name: gcc_r}]\n"
    )
    assert slowrun.main(["--config", str(path), "--batch", "s"]) == 0
    assert "gcc_r: skipped, not staged" in capsys.readouterr().out
    assert not (
        results.batch_dir("spec_slowdown", "s") / "gcc_r_baseline"
    ).exists()


@pytest.mark.unit
@pytest.mark.parametrize("module", [slowrun, slowplot])
def test_run_and_plot_require_a_config(module: Any) -> None:
    """run.py and plot.py refuse to start without --config."""
    with pytest.raises(SystemExit):
        module.main([])


@pytest.mark.experiment
@pytest.mark.slow
def test_a_staged_benchmark_runs_under_the_baseline_and_a_defense(
    monkeypatch: pytest.MonkeyPatch, require_simulator: None
) -> None:
    """Under gem5, one staged benchmark runs under two configs alike."""
    # Not under /tmp: gem5 redirects guest paths there (see the README).
    root = paths.BUILD_DIR / "test-results"
    monkeypatch.setattr(paths, "RESULTS_DIR", root)
    shutil.rmtree(root, ignore_errors=True)
    if not (paths.SPEC_BIN_DIR / "mcf_r" / "mcf_r").exists():
        pytest.skip("mcf_r is not staged; run tools/stage-spec 505.mcf_r")
    batch = results.batch_dir("spec_slowdown", "e2e")
    base = slow.run_trial(_BENCH, "baseline", 1000000, batch)
    defended = slow.run_trial(_BENCH, "rfm", 1000000, batch)
    assert base["status"] == "ok", base["error"]
    assert defended["status"] == "ok", defended["error"]
    assert base["insts"] == defended["insts"]
    shutil.rmtree(root, ignore_errors=True)


@pytest.mark.unit
def test_threshold_defense_sets_half_of_trh(tmp_path: Path) -> None:
    """A "dream_trh<N>" configuration runs DREAM-C with T_TH = N / 2."""
    assert slow.split_threshold("dream_trh250") == ("dream", 250)
    assert slow.split_threshold("dream") == ("dream", None)
    path = slow.config_path("dream_trh250", tmp_path)
    text = yaml.safe_load(path.read_text(encoding="utf-8"))
    plugin = text["MemorySystem"]["BHDRAMController"]["plugins"][0]
    assert plugin["ControllerPlugin"]["threshold"] == 125
    with pytest.raises(ValueError):
        slow.check_defense("rfm_trh250")


@pytest.mark.regression
def test_work_dir_path_length_is_the_same_for_every_defense(
    tmp_path: Path,
) -> None:
    """A benchmark's trials run in equal-length paths whatever the defense.

    The path is copied onto the simulated stack and its length changed
    simulated time by up to 0.5%, which showed up as DREAM-C "faster" than the
    baseline when the directory was named after the defense.
    """
    names = ["baseline_allbank", "dream", "dream_trh4096", "prac"]
    dirs = {slow.work_dir(tmp_path, "omnetpp_r", d) for d in names}
    assert len(dirs) == len(names)
    assert len({len(str(d)) for d in dirs}) == 1


@pytest.mark.unit
def test_threshold_defenses_set_their_own_parameters(tmp_path: Path) -> None:
    """PRAC and TPRAC at T_RH back off at T_RH / 2; TPRAC sizes its window."""
    prac = yaml.safe_load(
        slow.config_path("prac_trh512", tmp_path / "p").read_text()
    )
    plugins = prac["MemorySystem"]["BHDRAMController"]["plugins"]
    assert plugins[0]["ControllerPlugin"]["abo_threshold"] == 256
    tprac = yaml.safe_load(
        slow.config_path("tprac_trh512", tmp_path / "t").read_text()
    )
    by_impl = {
        p["ControllerPlugin"]["impl"]: p["ControllerPlugin"]
        for p in tprac["MemorySystem"]["BHDRAMController"]["plugins"]
    }
    assert by_impl["PRAC"]["abo_threshold"] == 256
    assert by_impl["TPRAC"]["tb_rfm_window_ns"] == 256 * slow.ACT_NS


@pytest.mark.unit
def test_each_technique_has_its_own_control() -> None:
    """DREAM-C has the all-bank control; PRAC and TPRAC the plain baseline."""
    assert slow.control("dream_trh128") == "baseline_allbank"
    assert slow.control("prac") == "baseline"
    assert slow.control("tprac_trh4096") == "baseline"


@pytest.mark.unit
def test_matched_controls_normalize_each_technique_separately() -> None:
    """A defense's slowdown uses the time of its own control."""
    config = slow.SlowdownConfig(
        "x",
        1,
        ("baseline", "baseline_allbank", "dream", "prac"),
        (slow.Benchmark("mcf_r"),),
        matched_controls=True,
    )
    seconds = {
        "baseline": 1.0,
        "baseline_allbank": 2.0,
        "dream": 2.2,
        "prac": 1.1,
    }
    records = {
        slow.trial_name("mcf_r", d): {"status": "ok", "sim_seconds": t}
        for d, t in seconds.items()
    }
    row = slowplot.slowdowns(config, records)["mcf_r"]
    assert row["dream"] == pytest.approx(1.1)
    assert row["prac"] == pytest.approx(1.1)
