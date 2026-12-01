"""SRS in the simulator: its debug log replayed against the paper."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, Tuple

import pytest

from leakyhammer import paths, sim, srs_trace
from leakyhammer.defenses import get_defense

RUNS = {
    "default": {},
    "placing_back": {
        "swap_threshold": 8,
        "num_hrt_entries": 16,
        "num_rit_entries": 600,
        "reset_period_ns": 250000,
        "lazy_period_ns": 8000,
    },
    "crowded": {
        "swap_threshold": 4,
        "num_hrt_entries": 6,
        "num_rit_entries": 1200,
        "reset_period_ns": 400000,
        "lazy_period_ns": 20000,
    },
}
"""Plugin overrides of the three traced runs: the tracked configuration, and
two with a low threshold, a small tracker and short epochs and place-back
periods, so that rows are placed back and the tracker spills and resets."""

Traces = Dict[str, Tuple[srs_trace.SrsTrace, Path]]


@pytest.fixture(scope="module")
def traces(tmp_path_factory: pytest.TempPathFactory) -> Traces:
    """Runs the SRS proof of concept with debug on, once per variant."""
    if not paths.GEM5_BIN.exists():
        pytest.skip("gem5 is not built; run tools/build")
    if not (paths.ATTACK_BIN_DIR / "srs_poc_sender").exists():
        pytest.skip("attack programs are not built; run tools/build --attacks")
    root = tmp_path_factory.mktemp("srs_traces")

    def run(item: Tuple[str, Dict[str, int]]) -> Tuple[str, Path]:
        name, overrides = item
        out_dir = root / name
        out_dir.mkdir()
        simulation = sim.poc(
            get_defense("srs"), out_dir, {"debug": True, **overrides}
        )
        return name, simulation.run()

    with ThreadPoolExecutor(max_workers=len(RUNS)) as pool:
        logs = dict(pool.map(run, RUNS.items()))
    return {n: (srs_trace.parse_trace(p), p) for n, p in logs.items()}


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.parametrize("name", list(RUNS))
def test_every_logged_step_follows_the_specified_algorithm(
    traces: Traces, name: str
) -> None:
    """Tracker counts, triggers, partners and the permutation replay cleanly."""
    trace, _ = traces[name]
    check = srs_trace.check_trace(trace)
    assert check.violations == []
    assert check.acts > 1000
    assert check.swaps > 0
    # A line cut in half by guest output is lost, never rewritten.
    assert check.desyncs <= 0.01 * check.acts


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.parametrize("name", list(RUNS))
def test_the_replay_matches_the_plugins_own_counters(
    traces: Traces, name: str
) -> None:
    """Swaps and place-backs in the log equal the counts the plugin keeps."""
    trace, log = traces[name]
    check = srs_trace.check_trace(trace)
    swaps = srs_trace.parse_counter(log, "srs_num_swaps")
    placebacks = srs_trace.parse_counter(log, "srs_num_placebacks")
    assert srs_trace.parse_counter(log, "srs_table_mismatches") == 0
    assert 0.98 * swaps <= check.swaps <= swaps
    assert 0.98 * placebacks - 1 <= check.placebacks <= placebacks


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.parametrize("name", list(RUNS))
def test_a_row_hit_again_is_swapped_again_and_never_unswapped(
    traces: Traces, name: str
) -> None:
    """Most swaps move a row already moved earlier, with no undo first."""
    trace, _ = traces[name]
    check = srs_trace.check_trace(trace)
    assert check.chained > 0.5 * check.swaps
    # One mitigation swap per trigger, so swaps never outnumber triggers.
    triggers = sum(
        1
        for e in trace.of_kind("act")
        if e.b and e.b % trace.number("threshold") == 0
    )
    assert check.swaps <= triggers


@pytest.mark.integration
@pytest.mark.slow
def test_place_backs_happen_only_after_an_epoch_and_only_when_configured(
    traces: Traces,
) -> None:
    """The default run is under one epoch and places nothing back."""
    default = srs_trace.check_trace(traces["default"][0])
    assert default.resets == 0
    assert default.placebacks == 0
    for name in ("placing_back", "crowded"):
        check = srs_trace.check_trace(traces[name][0])
        assert check.resets > 0
        assert check.placebacks > 0


@pytest.mark.integration
@pytest.mark.slow
def test_a_swap_moves_four_rows_of_bursts_and_stalls_the_channel(
    traces: Traces,
) -> None:
    """A swap is 4 x 64 bursts and holds the channel 1.5 to 2.6 us."""
    whole = []
    for trace, _ in traces.values():
        assert trace.number("bursts_per_row") == 64
        whole += [ns for cmds, ns in trace.swap_durations_ns() if cmds == 256]
    assert len(whole) >= 5
    mean = sum(whole) / len(whole)
    assert 1460 <= mean <= 1.8 * 1460


@pytest.mark.integration
@pytest.mark.slow
def test_a_swap_activates_each_of_its_rows_once(traces: Traces) -> None:
    """A swap activates each row once, twice if a refresh interrupts it."""
    counts = []
    for trace, _ in traces.values():
        counts += [
            a for pair in srs_trace.swap_activations(trace) for a in pair
        ]
    assert len(counts) >= 10
    assert set(counts) <= {1, 2}
    assert counts.count(1) >= 0.8 * len(counts)
