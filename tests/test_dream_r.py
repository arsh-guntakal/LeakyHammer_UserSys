"""DREAM-R in the simulator: its debug log replayed against the paper."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, Tuple

import pytest

from leakyhammer import dream_r_trace, paths, sim
from leakyhammer.defenses import get_defense

RUNS = {
    "mint": {},
    "mint_small_window": {"mint_window": 8, "rmaq_entries": 3},
    "para": {"tracker": "para", "para_p_inv": 16},
    "para_low_atm": {"tracker": "para", "para_p_inv": 40, "atm_threshold": 4},
}
"""Plugin overrides of the traced runs: the tracked configuration (MINT, W 50),
MINT with a short window and a rate-limit queue, PARA, and PARA with an ATM
threshold low enough that the sampled row is activated past it."""

Traces = Dict[str, Tuple[dream_r_trace.DreamRTrace, Path]]

GROUP_SIZE = 8
DRFMSB_NS = 240


@pytest.fixture(scope="module")
def traces(tmp_path_factory: pytest.TempPathFactory) -> Traces:
    """Runs the proof of concept's hammering with debug on, once per variant."""
    if not paths.GEM5_BIN.exists():
        pytest.skip("gem5 is not built; run tools/build")
    if not (paths.ATTACK_BIN_DIR / "dream_r_poc_sender").exists():
        pytest.skip("attack programs are not built; run tools/build --attacks")
    root = tmp_path_factory.mktemp("dream_r_traces")

    def run(item: Tuple[str, Dict[str, object]]) -> Tuple[str, Path]:
        name, overrides = item
        out_dir = root / name
        out_dir.mkdir()
        simulation = sim.poc(
            get_defense("dream_r"), out_dir, {"debug": True, **overrides}
        )
        return name, simulation.run()

    with ThreadPoolExecutor(max_workers=len(RUNS)) as pool:
        logs = dict(pool.map(run, RUNS.items()))
    return {n: (dream_r_trace.parse_trace(p), p) for n, p in logs.items()}


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.parametrize("name", list(RUNS))
def test_every_logged_step_follows_the_papers_rules(
    traces: Traces, name: str
) -> None:
    """DARs, ATM, windows, held rows, groups and rate limit replay cleanly."""
    trace, _ = traces[name]
    check = dream_r_trace.check_trace(trace)
    assert check.violations == []
    assert check.acts > 1000
    assert check.rounds > 0
    # A line cut in half by guest output is lost, never rewritten.
    assert check.desyncs <= 0.02 * check.rounds + 2
    assert check.unexplained_skips <= 0.1 * check.skips + 2


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.parametrize("name", list(RUNS))
def test_the_log_agrees_with_the_plugins_own_counters(
    traces: Traces, name: str
) -> None:
    """Parsed rounds and commands match counts the plugin keeps itself."""
    trace, log = traces[name]
    rounds = dream_r_trace.parse_counter(log, "dream_r_num_rounds")
    drfm = dream_r_trace.parse_counter(log, "dream_r_num_drfm")
    acts = dream_r_trace.parse_counter(log, "dream_r_num_acts")
    assert drfm == GROUP_SIZE * rounds
    assert 0.99 * rounds <= len(trace.of_kind("drfm")) <= rounds
    assert 0.99 * acts <= len(trace.of_kind("act")) <= acts
    reasons = sum(
        dream_r_trace.parse_counter(log, f"dream_r_{why}_rounds")
        for why in ("atm", "window", "sample")
    )
    assert reasons == rounds


@pytest.mark.integration
@pytest.mark.slow
def test_each_tracker_triggers_rounds_only_for_its_own_reasons(
    traces: Traces,
) -> None:
    """MINT rounds are window ends or ATM; PARA rounds are samples or ATM."""
    for name, expected in (
        ("mint", {"window", "atm"}),
        ("mint_small_window", {"window", "atm"}),
        ("para", {"sample", "atm"}),
        ("para_low_atm", {"sample", "atm"}),
    ):
        reasons = {e.detail for e in traces[name][0].of_kind("drfm")}
        assert reasons <= expected, name


@pytest.mark.integration
@pytest.mark.slow
def test_a_low_atm_threshold_forces_rounds_by_monitoring_alone(
    traces: Traces,
) -> None:
    """With ATM-TH 4 many rounds come from re-activating the sampled row."""
    _, low = traces["para_low_atm"]
    _, default = traces["para"]
    atm_low = dream_r_trace.parse_counter(low, "dream_r_atm_rounds")
    atm_default = dream_r_trace.parse_counter(default, "dream_r_atm_rounds")
    assert atm_low > atm_default


@pytest.mark.integration
@pytest.mark.slow
def test_the_small_window_with_a_queue_skips_recently_sampled_rows(
    traces: Traces,
) -> None:
    """The rate-limit queue skips repeated selections of a row."""
    trace, log = traces["mint_small_window"]
    assert dream_r_trace.parse_counter(log, "dream_r_rmaq_skips") > 0
    assert len(trace.of_kind("skip")) > 0


@pytest.mark.integration
@pytest.mark.slow
def test_the_model_uses_the_papers_drfmsb_time_and_derived_parameters(
    traces: Traces,
) -> None:
    """A DRFMsb blocks its bank 240 ns; trh 1024 gives p = 1/50 and W = 50."""
    config = traces["mint"][0]
    assert config.number("ndrfmsb") * config.number("tck_ps") == pytest.approx(
        DRFMSB_NS * 1000, abs=1000
    )
    assert config.number("mint_window") == 50
    assert config.number("atm_threshold") == 20
    assert config.number("rmaq_entries") == 3
    assert traces["para"][0].number("atm_threshold") == 20
