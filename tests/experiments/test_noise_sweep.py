"""The noise-sweep experiment: config, trials, execution, and reporting."""

import shutil
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pandas as pd
import pytest

from leakyhammer import paths, results, sim
from leakyhammer.experiments.noise_sweep import main as ns
from leakyhammer.experiments.noise_sweep import plot as nsplot
from leakyhammer.experiments.noise_sweep import run as nsrun


def _write(tmp_path: Path, text: str) -> Path:
    """Writes a config file and returns its path."""
    path = tmp_path / "c.yaml"
    path.write_text(text)
    return path


@pytest.fixture
def fake_gem5(
    transmission_log: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> Dict[str, int]:
    """Replaces gem5 with a canned log (382 errors); counts invocations."""
    calls = {"n": 0}

    def fake_run(
        self: sim.Simulation,
        timeout: Optional[float] = None,
    ) -> Path:
        calls["n"] += 1
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.log_path.write_text(transmission_log(errors=382))
        return self.log_path

    monkeypatch.setattr(sim.Simulation, "run", fake_run)
    return calls


@pytest.mark.unit
def test_default_config_is_the_reports_68_trial_matrix() -> None:
    """The default config expands to the 68 simulations of the full matrix."""
    trials = ns.trials(ns.load_config("default"))
    assert len(trials) == 68
    assert len({t.id for t in trials}) == 68, "trial ids must be unique"
    assert sum(t.noise_rate is None for t in trials) == 16


@pytest.mark.unit
def test_trial_ids_encode_overrides_and_rate() -> None:
    """Ids distinguish variants (threshold) and baseline from noise runs."""
    config = ns.load_config("dream_threshold")
    ids = {t.id for t in ns.trials(config)}
    assert "dream_threshold62_p0x55_r0" in ids
    assert "dream_threshold500_p0xFF_r325" in ids
    assert len(ns.trials(config)) == 80


@pytest.mark.unit
def test_config_rejects_bad_input(tmp_path: Path) -> None:
    """Unknown keys/defenses and bad overrides fail with clear errors."""
    with pytest.raises(ValueError, match="unknown key"):
        ns.load_config(_write(tmp_path, "variants: [{defense: rfm}]\nbogus: 1"))
    with pytest.raises(ValueError, match="Unknown defense"):
        ns.load_config(_write(tmp_path, "variants: [{defense: nope}]"))
    with pytest.raises(ValueError, match="takes no overrides"):
        ns.load_config(
            _write(tmp_path, "variants: [{defense: prac, overrides: {a: 1}}]")
        )
    with pytest.raises(ValueError, match="duplicate"):
        ns.load_config(
            _write(tmp_path, "variants: [{defense: rfm}, {defense: rfm}]")
        )
    with pytest.raises(FileNotFoundError):
        ns.load_config("does_not_exist")


@pytest.mark.unit
def test_per_variant_noise_rates_override_the_defaults(tmp_path: Path) -> None:
    """A variant's own noise_rates replace the defense's default rates."""
    config = ns.load_config(
        _write(
            tmp_path,
            "patterns: ['0x00']\nvariants: [{defense: rfm, noise_rates: [7]}]",
        )
    )
    assert [t.noise_rate for t in ns.trials(config)] == [None, 7]


@pytest.mark.unit
def test_baseline_and_noise_can_be_selected(tmp_path: Path) -> None:
    """ "noise: false" yields baseline only, so quick checks stay quick."""
    config = ns.load_config(
        _write(
            tmp_path,
            "noise: false\npatterns: ['0x00']\nvariants: [{defense: rfm}]",
        )
    )
    assert [t.noise_rate for t in ns.trials(config)] == [None]


@pytest.mark.unit
def test_variants_can_choose_baseline_or_noise(tmp_path: Path) -> None:
    """Per-variant switches override the sweep's, so one config can mix rows.

    This is how the report's table is assembled: its RFM baseline comes from
    a different code state than its RFM noise.
    """
    config = ns.load_config(
        _write(
            tmp_path,
            "patterns: ['0x00']\nvariants:\n"
            "  - {defense: rfm, baseline: false}\n"
            "  - {defense: rfm_prerevert, noise: false}\n",
        )
    )
    kinds = {
        (t.variant.defense, t.noise_rate is None) for t in ns.trials(config)
    }
    assert kinds == {("rfm", False), ("rfm_prerevert", True)}


@pytest.mark.unit
def test_variant_with_nothing_to_run_is_rejected(tmp_path: Path) -> None:
    """Disabling both baseline and noise for a variant is a mistake."""
    with pytest.raises(ValueError, match="neither baseline nor noise"):
        ns.load_config(
            _write(
                tmp_path,
                "variants: [{defense: rfm, baseline: false, noise: false}]",
            )
        )


@pytest.mark.unit
def test_run_trial_records_result_and_skips_when_done(
    results_root: Path, fake_gem5: Dict[str, int]
) -> None:
    """A finished trial is stored once; re-running skips it unless forced."""
    trial = ns.trials(ns.load_config("quick"))[-1]
    batch = results.batch_dir("noise_sweep", "t")
    record = ns.run_trial(trial, batch)
    assert record["status"] == "ok"
    assert (record["errors"], record["txn_time_ns"]) == (382, 16019371)
    assert record["params"]["defense"] == trial.variant.defense
    assert set(record["provenance"]) == {
        "git",
        "config_sha256",
        "programs_sha256",
        "guest_command",
    }
    assert record["provenance"]["guest_command"].startswith("./")
    assert fake_gem5["n"] == 1

    ns.run_trial(trial, batch)
    assert fake_gem5["n"] == 1, "finished trial must not be re-run"
    ns.run_trial(trial, batch, force=True)
    assert fake_gem5["n"] == 2


@pytest.mark.unit
@pytest.mark.regression
def test_crashed_simulation_is_recorded_not_raised(
    results_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gem5 crash becomes a failed record so a sweep keeps going.

    Regression test: crashed runs used to leave logs that parsed as -1 errors
    and silently poisoned the averages.
    """

    def crash(self: sim.Simulation, timeout: Optional[float] = None) -> Path:
        raise RuntimeError("gem5 exited with status 139")

    monkeypatch.setattr(sim.Simulation, "run", crash)
    trial = ns.trials(ns.load_config("quick"))[0]
    batch = results.batch_dir("noise_sweep", "t")
    record = ns.run_trial(trial, batch)
    assert record["status"] == "failed"
    assert "status 139" in record["error"]
    assert not results.is_done(batch / trial.id)


@pytest.mark.unit
def test_single_trial_command_line(
    results_root: Path,
    fake_gem5: Dict[str, int],
    capsys: pytest.CaptureFixture,
) -> None:
    """main.py runs exactly one trial and reports its outcome."""
    status = ns.main(
        ["--defense", "dream", "--pattern", "0x55", "--noise-rate", "263"]
    )
    assert status == 0 and fake_gem5["n"] == 1
    assert "errors 382/800" in capsys.readouterr().out
    assert (results_root / "noise_sweep" / "single").is_dir()


@pytest.mark.unit
@pytest.mark.parametrize("module", [nsrun, nsplot])
def test_sweep_and_plot_require_a_config(module: Any) -> None:
    """run.py and plot.py refuse to start without --config."""
    with pytest.raises(SystemExit):
        module.main([])


@pytest.mark.unit
def test_report_aggregates_and_flags_missing(
    results_root: Path, fake_gem5: Dict[str, int], tmp_path: Path
) -> None:
    """The table summarizes finished trials and says what is missing."""
    config = ns.load_config(
        _write(
            tmp_path,
            "patterns: ['0x55']\nnoise: false\nvariants: [{defense: dream}]",
        )
    )
    batch = results.batch_dir("noise_sweep", "t")
    for trial in ns.trials(config):
        ns.run_trial(trial, batch)
    lines = nsplot.report(config, batch)
    assert "baseline" in lines[1] and "dream" in lines[1]
    assert "0.4775" in lines[1]  # 382 errors / 800 bits
    shutil.rmtree(batch / ns.trials(config)[0].id)
    assert "missing 1 trials" in "\n".join(nsplot.report(config, batch))


@pytest.mark.unit
def test_frame_has_the_columns_the_figures_read(
    results_root: Path, fake_gem5: Dict[str, int]
) -> None:
    """The per-defense CSV keeps its column order and values."""
    trial = ns.trials(ns.load_config("quick"))[-1]
    record = ns.run_trial(trial, results.batch_dir("noise_sweep", "t"))
    frame = nsplot.frame([record])
    assert list(frame.columns) == nsplot.CSV_COLUMNS
    assert frame.iloc[0]["errors"] == 382


def _frame(rows: List[tuple]) -> "pd.DataFrame":
    """Builds a sweep table from (rate, errors, time_ns) rows of 800 bits."""
    return pd.DataFrame(
        [
            {
                "rate": rate,
                "pattern": "0x55",
                "sent": "0" * 800,
                "received": "0" * 800,
                "time": time,
                "errors": errors,
            }
            for rate, errors, time in rows
        ]
    )


@pytest.mark.unit
def test_capacity_by_rate_uses_the_mean_error_rate() -> None:
    """Capacity per rate is raw * (1 - H(mean BER)), averaged over patterns."""
    frame = _frame(
        [(0, 0, 16_000_000), (0, 0, 16_000_000), (200, 400, 16_000_000)]
    )
    curve = nsplot.capacity_by_rate(frame, 100).set_index("rate")
    assert curve.loc[0, "capacity_kbps"] == pytest.approx(
        curve.loc[0, "raw_kbps"]
    )
    assert curve.loc[200, "ber"] == pytest.approx(0.5)
    assert curve.loc[200, "capacity_kbps"] == pytest.approx(0.0)


@pytest.mark.unit
@pytest.mark.regression
def test_capacity_at_a_rate_does_not_depend_on_the_other_rates() -> None:
    """Dropping other noise rates from a sweep leaves a rate's value alone.

    Regression test: the figure used to normalize noise to a "% intensity"
    from the smallest and largest rate present, so its reported capacity
    depended on which rates the sweep happened to contain, and it drew
    reference lines copied from the paper at fixed positions.
    """
    full = _frame(
        [(200, 40, 16_000_000), (263, 10, 16_000_000), (325, 0, 16_000_000)]
    )
    subset = full[full["rate"] != 325]
    assert (
        nsplot.capacity_by_rate(full, 100).set_index("rate").loc[263].tolist()
        == nsplot.capacity_by_rate(subset, 100)
        .set_index("rate")
        .loc[263]
        .tolist()
    )


@pytest.mark.unit
def test_capacity_figure_is_drawn_and_returns_capacity_by_rate(
    tmp_path: Path,
) -> None:
    """The figure is written and the capacity at each measured rate returned."""
    frame = _frame(
        [(0, 8, 16_000_000), (200, 100, 16_000_000), (325, 300, 16_000_000)]
    )
    out = tmp_path / "f.pdf"
    capacity = nsplot.plot_capacity(frame, out, 100, "rfm")
    assert out.stat().st_size > 1000
    assert sorted(capacity) == [0, 200, 325]
    assert capacity[0] > capacity[200] > capacity[325]


@pytest.mark.experiment
@pytest.mark.slow
def test_one_real_trial_end_to_end(
    results_root: Path, require_simulator: None, tmp_path: Path
) -> None:
    """A real 5-byte RFM trial runs through gem5 and is stored and plotted.

    Uses a short message so the simulation takes seconds, not minutes.
    """
    config = ns.load_config(
        _write(
            tmp_path,
            "patterns: ['0x00']\nmsg_bytes: 5\nnoise: false\n"
            "variants: [{defense: rfm}]",
        )
    )
    batch = results.batch_dir("noise_sweep", "e2e")
    (trial,) = ns.trials(config)
    record = ns.run_trial(trial, batch)
    assert record["status"] == "ok", record["error"]
    assert len(record["sent"]) == 40
    assert record["resyncs"] == 0
    assert nsplot.report(config, batch)[1].startswith("rfm")


@pytest.mark.experiment
@pytest.mark.slow
def test_prerevert_rfm_decodes_alternating_bits_without_errors(
    results_root: Path, require_simulator: None, tmp_path: Path
) -> None:
    """The legacy RFM decodes 0x55 with no errors, as in the report's baseline.

    The report's RFM baseline (BER 0.000) comes from the pre-revert code, and
    the alternating pattern is the one the current RFM gets wrong, so this
    guards the legacy variant (programs plus timing overrides) end to end.
    """
    if not (paths.ATTACK_BIN_DIR / "rfm_prerevert_sender").exists():
        pytest.skip("rfm_prerevert programs are not built")
    config = ns.load_config(
        _write(
            tmp_path,
            "patterns: ['0x55']\nmsg_bytes: 25\nnoise: false\n"
            "variants: [{defense: rfm_prerevert}]",
        )
    )
    (trial,) = ns.trials(config)
    record = ns.run_trial(trial, results.batch_dir("noise_sweep", "legacy"))
    assert record["status"] == "ok", record["error"]
    assert len(record["sent"]) == 200
    assert record["errors"] == 0
    assert record["resyncs"] == 0


@pytest.mark.unit
def test_parse_swap_triggers_reads_the_rrs_stats(tmp_path: Path) -> None:
    """RRS's triggers are its 'rss_num_swaps' minus its 'rss_num_reswaps'."""
    log = tmp_path / "sim.log"
    log.write_text(
        "rss_num_reswaps: 630\nrss_swap_acts: 10\n"
        "rss_num_swaps: 1262\nrss_num_unswaps: 0\n"
    )
    assert nsplot.parse_swap_triggers(log) == 632


@pytest.mark.unit
@pytest.mark.regression
def test_rrs_and_srs_triggers_match_for_the_same_activity(
    tmp_path: Path,
) -> None:
    """The same number of threshold triggers gives the same count for both.

    The table used to show the plugins' raw swap totals. RRS counts a reswap
    (a row swapped earlier in the epoch triggering again, which moves both
    rows of its pair) as two swaps, so for a sender that keeps hammering the
    same rows RRS showed about twice SRS's swaps (1262 vs. 605 at T_S 50)
    while both defenses had fired about as often (632 vs. 605 triggers).
    These logs are the T_S 800 trials, where both fired 80 times.
    """
    rrs = tmp_path / "rrs.log"
    rrs.write_text(
        "rss_num_reswaps: 78\nrss_num_swaps: 158\nrss_num_unswaps: 0\n"
    )
    srs = tmp_path / "srs.log"
    srs.write_text("srs_num_placebacks: 0\nsrs_num_swaps: 80\n")
    assert nsplot.parse_swap_triggers(rrs) == 80
    assert nsplot.parse_swap_triggers(srs) == 80


@pytest.mark.unit
def test_parse_swap_triggers_missing_is_none(tmp_path: Path) -> None:
    """A missing log, or one without the stats it needs, yields None."""
    assert nsplot.parse_swap_triggers(tmp_path / "nope.log") is None
    (tmp_path / "x.log").write_text("no swaps logged here\n")
    assert nsplot.parse_swap_triggers(tmp_path / "x.log") is None
    # Without RRS's reswaps its triggers are unknown, not its swaps.
    (tmp_path / "rrs.log").write_text("rss_num_swaps: 1262\n")
    assert nsplot.parse_swap_triggers(tmp_path / "rrs.log") is None


@pytest.mark.unit
def test_threshold_caption_states_thresholds_capacity_and_window() -> None:
    """The caption gives the T_S range, the capacity range and the window."""
    rows = [
        nsplot.ThresholdRow("50", 20.0, 1262.0, 0.11, 23.6, 6.9),
        nsplot.ThresholdRow("800", 20.0, 40.0, 0.49, 0.2, None),
    ]
    caption = nsplot.threshold_caption(rows, "RRS")
    assert caption == (
        "RRS, T_S 50-800: baseline capacity 0.2-23.6 Kbps; fixed 20 µs window."
    )


@pytest.mark.unit
def test_threshold_table_figure_is_drawn(tmp_path: Path) -> None:
    """Threshold rows render to a non-empty table figure."""
    rows = [
        nsplot.ThresholdRow("50", 20.0, 1262.0, 0.11, 23.6, 6.9),
        nsplot.ThresholdRow("800", 20.0, 40.0, 0.44, 0.5, None),
    ]
    out = tmp_path / "t.pdf"
    nsplot.plot_threshold_table(
        rows, out, "RRS", nsplot.threshold_caption(rows, "RRS")
    )
    assert out.stat().st_size > 1000


@pytest.mark.unit
def test_threshold_rows_label_by_swap_threshold(
    tmp_path: Path, results_root: Path, fake_gem5: Dict[str, int]
) -> None:
    """threshold_rows labels rows by T_S and fills baseline BER/capacity."""
    config = ns.load_config(
        _write(
            tmp_path,
            "patterns: ['0x55']\nmsg_bytes: 100\nnoise: false\n"
            "variants:\n"
            "  - defense: rrs\n"
            "    overrides: {rss_threshold: 50, num_hrt_entries: 13654, "
            "num_rit_entries: 54616}\n",
        )
    )
    batch = results.batch_dir(ns.EXPERIMENT, "t")
    for trial in ns.trials(config):
        ns.run_trial(trial, batch)
    rows = nsplot.threshold_rows(config, batch)
    assert len(rows) == 1
    assert rows[0].threshold == "50"
    assert rows[0].ber is not None and rows[0].capacity is not None
    assert rows[0].capacity_noise is None


def _window_config(tmp_path: Path, *variants: str) -> ns.SweepConfig:
    """Loads a one-pattern RRS config from "T_S:window" variant specs."""
    lines = ["patterns: ['0xFF']", "msg_bytes: 100", "variants:"]
    for spec in variants:
        threshold, _, window = spec.partition(":")
        lines.append("  - defense: rrs")
        lines.append(f"    overrides: {{rss_threshold: {threshold}}}")
        if window:
            lines.append(f"    txn_period_ns: {window}")
    return ns.load_config(_write(tmp_path, "\n".join(lines) + "\n"))


@pytest.mark.unit
def test_window_override_reaches_the_programs_and_the_record(
    tmp_path: Path, results_root: Path, fake_gem5: Dict[str, int]
) -> None:
    """A variant's txn_period_ns is what the guest programs get and recorded."""
    config = _window_config(tmp_path, "100:40000")
    baseline, noisy = ns.trials(config)[0], ns.trials(config)[-1]
    batch = results.batch_dir(ns.EXPERIMENT, "t")
    command = " ".join(noisy.simulation(batch).command)
    assert "40000 100 0xFF" in command
    # The noise generator runs for 1.5x the message: 40 us x 800 bits x 1.5.
    assert "48000000.0" in command
    record = ns.run_trial(baseline, batch)
    assert record["params"]["txn_period_ns"] == 40000


@pytest.mark.unit
def test_window_override_names_the_variant_and_default_is_unchanged(
    tmp_path: Path,
) -> None:
    """Variants differing only in window are distinct; no window, no suffix."""
    config = _window_config(tmp_path, "100", "100:40000")
    default, scaled = config.variants
    assert default.window_ns == ns.get_defense("rrs").txn_period_ns
    assert default.name == "rrs_rss_threshold100"
    assert scaled.window_ns == 40000
    assert scaled.name == "rrs_rss_threshold100_txn_period_ns40000"
    assert scaled.label.endswith("@40000ns")
    assert len({t.id for t in ns.trials(config)}) == len(ns.trials(config))


@pytest.mark.unit
@pytest.mark.parametrize("bad", ["0", "-5", "fast", "true", "1.5"])
def test_config_rejects_a_bad_window(tmp_path: Path, bad: str) -> None:
    """txn_period_ns must be a positive integer."""
    with pytest.raises(ValueError, match="txn_period_ns"):
        _window_config(tmp_path, f"100:{bad}")


@pytest.mark.unit
def test_threshold_rows_sorted_by_threshold_with_their_windows(
    tmp_path: Path, results_root: Path, fake_gem5: Dict[str, int]
) -> None:
    """Rows come out in ascending T_S, whatever the config's order."""
    config = _window_config(tmp_path, "200:80000", "100:40000")
    batch = results.batch_dir(ns.EXPERIMENT, "t")
    for trial in ns.trials(config):
        ns.run_trial(trial, batch)
    rows = nsplot.threshold_rows(config, batch)
    assert [r.threshold for r in rows] == ["100", "200"]
    assert [r.window_us for r in rows] == [40.0, 80.0]
    caption = nsplot.threshold_caption(rows, "RRS")
    assert caption.startswith("RRS, T_S 100-200:")
    assert "window scaled with T_S (40-80 µs)" in caption


@pytest.mark.unit
@pytest.mark.parametrize(
    "fixed_name,key",
    [
        ("rrs_threshold", "rss_threshold"),
        ("srs_low_threshold", "swap_threshold"),
    ],
)
def test_scaled_sweep_differs_from_the_fixed_one_only_in_window(
    fixed_name: str, key: str
) -> None:
    """A *_scaled sweep re-measures its fixed sweep with windows ∝ T_S.

    The comparison between the two sweeps is only valid if the window is the
    one thing that changes; the T_S-50 variant keeps the default window.
    """
    fixed = ns.load_config(fixed_name)
    scaled = ns.load_config(f"{fixed_name}_scaled")
    assert {(v.defense, v.overrides) for v in fixed.variants} == {
        (v.defense, v.overrides) for v in scaled.variants
    }
    assert (fixed.patterns, fixed.msg_bytes) == (
        scaled.patterns,
        scaled.msg_bytes,
    )
    assert all(v.txn_period_ns is None for v in fixed.variants)
    per_threshold = {
        v.window_ns / dict(v.overrides)[key] for v in scaled.variants
    }
    assert len(per_threshold) == 1
    (at_50,) = [v for v in scaled.variants if dict(v.overrides)[key] == 50]
    assert at_50.window_ns == at_50.spec.txn_period_ns


@pytest.mark.unit
def test_rrs_low_sweep_differs_from_the_rrs_one_only_in_receiver() -> None:
    """rrs_low_threshold_scaled re-measures rrs_threshold_scaled's points."""
    rrs = ns.load_config("rrs_threshold_scaled")
    low = ns.load_config("rrs_low_threshold_scaled")
    assert {v.defense for v in low.variants} == {"rrs_low"}
    assert [(v.overrides, v.window_ns) for v in low.variants] == [
        (v.overrides, v.window_ns) for v in rrs.variants
    ]
    assert (low.patterns, low.msg_bytes) == (rrs.patterns, rrs.msg_bytes)


@pytest.mark.unit
def test_rrs_and_srs_threshold_sweeps_measure_the_same_points() -> None:
    """The RRS and SRS sweeps use the same thresholds and table sizes."""

    def points(name: str, key: str) -> set:
        return {
            tuple(
                sorted(
                    ("T_S" if k == key else k, val) for k, val in v.overrides
                )
            )
            for v in ns.load_config(name).variants
        }

    assert points("rrs_threshold", "rss_threshold") == points(
        "srs_low_threshold", "swap_threshold"
    )


@pytest.mark.unit
def test_srs_swaps_and_threshold_label_the_table(
    tmp_path: Path, results_root: Path, fake_gem5: Dict[str, int]
) -> None:
    """SRS rows are labelled by swap_threshold and titled SRS."""
    config = ns.load_config(
        _write(
            tmp_path,
            "patterns: ['0x55']\nnoise: false\nvariants:\n"
            "  - {defense: srs_low, overrides: {swap_threshold: 100}}\n",
        )
    )
    batch = results.batch_dir(ns.EXPERIMENT, "t")
    for trial in ns.trials(config):
        ns.run_trial(trial, batch)
    rows = nsplot.threshold_rows(config, batch)
    assert [r.threshold for r in rows] == ["100"]
    name = nsplot.defense_name(config)
    assert name == "SRS"
    assert nsplot.threshold_caption(rows, name).startswith("SRS, T_S 100:")
    assert nsplot.defense_name(ns.load_config("rrs_threshold")) == "RRS"


@pytest.mark.unit
def test_parse_swap_triggers_reads_the_srs_stat(tmp_path: Path) -> None:
    """SRS's triggers are its 'srs_num_swaps', one row moved per trigger."""
    log = tmp_path / "sim.log"
    log.write_text("srs_swap_acts: 3\nsrs_num_swaps: 412\n")
    assert nsplot.parse_swap_triggers(log) == 412
