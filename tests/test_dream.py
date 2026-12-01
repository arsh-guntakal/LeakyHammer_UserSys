"""DREAM-C in the simulator: its debug log replayed against the paper."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, Tuple

import pytest

from leakyhammer import dream_trace, paths, sim
from leakyhammer.defenses import get_defense

RUNS = {
    "default": {},
    "low_threshold": {"threshold": 6},
    "sharing_2": {"vertical_sharing": 2, "gang_size": 64},
}
"""Plugin overrides of three traced runs: the tracked configuration, a low
threshold that reaches the rate limit, and two rows of each bank per gang."""

TCK_PS = 625
DRFMAB_NS = 280
ROUND_NS = 411
TREFW_MS = 32


@pytest.fixture(scope="module")
def traces(
    tmp_path_factory: pytest.TempPathFactory,
) -> Dict[str, Tuple[dream_trace.DreamTrace, Path]]:
    """Runs the DREAM-C proof of concept with debug on, once per variant."""
    if not paths.GEM5_BIN.exists():
        pytest.skip("gem5 is not built; run tools/build")
    if not (paths.ATTACK_BIN_DIR / "dream_poc_sender").exists():
        pytest.skip("attack programs are not built; run tools/build --attacks")
    root = tmp_path_factory.mktemp("dream_traces")

    def run(item: Tuple[str, Dict[str, int]]) -> Tuple[str, Path]:
        name, overrides = item
        out_dir = root / name
        out_dir.mkdir()
        simulation = sim.poc(
            get_defense("dream"), out_dir, {"debug": True, **overrides}
        )
        return name, simulation.run()

    with ThreadPoolExecutor(max_workers=len(RUNS)) as pool:
        logs = dict(pool.map(run, RUNS.items()))
    return {n: (dream_trace.parse_trace(p), p) for n, p in logs.items()}


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.parametrize("name", list(RUNS))
def test_every_logged_step_follows_the_specified_algorithm(
    traces: Dict[str, Tuple[dream_trace.DreamTrace, Path]], name: str
) -> None:
    """Counts, grouping, restarts, resets and rate limit replay cleanly."""
    trace, _ = traces[name]
    check = dream_trace.check_trace(trace)
    assert check.violations == []
    assert check.acts > 5000
    assert check.hits > 0
    # A line cut in half by guest output is lost, never rewritten.
    assert check.desyncs <= 0.01 * check.acts
    assert check.unmatched_at_threshold <= 0.01 * check.hits


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.parametrize("name", list(RUNS))
def test_the_log_agrees_with_the_plugins_own_counters(
    traces: Dict[str, Tuple[dream_trace.DreamTrace, Path]], name: str
) -> None:
    """Parsed lines match the plugin's own counts, up to cut lines."""
    trace, log = traces[name]
    sharing = trace.number("vertical_sharing")
    acts = dream_trace.parse_counter(log, "dream_num_acts")
    rounds = dream_trace.parse_counter(log, "dream_num_mitigation")
    skips = dream_trace.parse_counter(log, "dream_num_skips")
    drfm = dream_trace.parse_counter(log, "dream_num_drfm")
    assert drfm == sharing * rounds
    assert len(trace.of_kind("act")) <= acts
    assert len(trace.of_kind("act")) >= 0.99 * acts
    assert 0.99 * rounds <= len(trace.of_kind("hit")) <= rounds
    assert len(trace.of_kind("skip")) <= skips


@pytest.mark.integration
@pytest.mark.slow
def test_a_low_threshold_reaches_the_rate_limit_and_a_high_one_does_not(
    traces: Dict[str, Tuple[dream_trace.DreamTrace, Path]],
) -> None:
    """Rounds are skipped only when a group is hit again within two tREFI."""
    low = dream_trace.check_trace(traces["low_threshold"][0])
    default = dream_trace.check_trace(traces["default"][0])
    assert low.skips > 0
    assert default.skips == 0


@pytest.mark.integration
@pytest.mark.slow
def test_each_round_issues_one_drfm_per_shared_row(
    traces: Dict[str, Tuple[dream_trace.DreamTrace, Path]],
) -> None:
    """Sharing of 2 issues two DRFMab per round; the default issues one."""
    for name, expected in (("default", 1), ("sharing_2", 2)):
        hits = traces[name][0].of_kind("hit")
        assert hits and {h.drfm for h in hits} == {expected}


@pytest.mark.integration
@pytest.mark.slow
def test_the_model_uses_the_papers_drfm_and_reset_times(
    traces: Dict[str, Tuple[dream_trace.DreamTrace, Path]],
) -> None:
    """A round blocks the rank 411 ns; every entry resets once per 32 ms."""
    config = traces["default"][0]
    tck = config.number("tck_ps")
    assert tck == TCK_PS
    round_ps = config.number("ndrfmab") * tck
    assert round_ps == pytest.approx(ROUND_NS * 1000, abs=1000)
    assert round_ps > DRFMAB_NS * 1000
    window_ps = (
        config.number("clk_per_entry_reset")
        * config.number("dct_entries_per_subch")
        * tck
    )
    assert window_ps == pytest.approx(TREFW_MS * 10**9, rel=0.001)
    assert config.number("rmaq_entries") == 18
