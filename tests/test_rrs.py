"""RRS in the simulator: its debug log replayed against the paper."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, Tuple

import pytest

from leakyhammer import paths, rrs_trace, sim
from leakyhammer.defenses import get_defense

RUNS = {
    "default": {},
    "evicting": {
        "rss_threshold": 8,
        "num_hrt_entries": 16,
        "num_rit_entries": 80,
        "reset_period_ns": 250000,
    },
    "crowded": {
        "rss_threshold": 4,
        "num_hrt_entries": 6,
        "num_rit_entries": 120,
        "reset_period_ns": 400000,
    },
}
"""Plugin overrides of the three traced runs: the tracked configuration, and
two with a low threshold, a small tracker and short epochs so that the table
evicts, pairs are undone and re-swapped, and the tracker spills and resets."""

PAPER_SWAP_NS = 1460
"""One swap (four row transfers) in the paper's analysis."""

Traces = Dict[str, Tuple[rrs_trace.RrsTrace, Path]]


@pytest.fixture(scope="module")
def traces(tmp_path_factory: pytest.TempPathFactory) -> Traces:
    """Runs the RRS proof of concept with debug on, once per variant."""
    if not paths.GEM5_BIN.exists():
        pytest.skip("gem5 is not built; run tools/build")
    if not (paths.ATTACK_BIN_DIR / "rrs_poc_sender").exists():
        pytest.skip("attack programs are not built; run tools/build --attacks")
    root = tmp_path_factory.mktemp("rrs_traces")

    def run(item: Tuple[str, Dict[str, int]]) -> Tuple[str, Path]:
        name, overrides = item
        out_dir = root / name
        out_dir.mkdir()
        simulation = sim.poc(
            get_defense("rrs"), out_dir, {"debug": True, **overrides}
        )
        return name, simulation.run()

    with ThreadPoolExecutor(max_workers=len(RUNS)) as pool:
        logs = dict(pool.map(run, RUNS.items()))
    return {n: (rrs_trace.parse_trace(p), p) for n, p in logs.items()}


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.parametrize("name", list(RUNS))
def test_every_logged_step_follows_the_specified_algorithm(
    traces: Traces, name: str
) -> None:
    """Tracker counts, swap triggers, destinations and table replay cleanly."""
    trace, _ = traces[name]
    check = rrs_trace.check_trace(trace)
    assert check.violations == []
    assert check.acts > 1000
    assert check.swaps > 0
    # A line cut in half by guest output is lost, never rewritten.
    assert check.desyncs <= 3


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.parametrize("name", list(RUNS))
def test_the_replay_matches_the_plugins_own_counters(
    traces: Traces, name: str
) -> None:
    """Swaps and unswaps in the log equal the counts the plugin keeps."""
    trace, log = traces[name]
    check = rrs_trace.check_trace(trace)
    swaps = rrs_trace.parse_counter(log, "rss_num_swaps")
    unswaps = rrs_trace.parse_counter(log, "rss_num_unswaps")
    assert rrs_trace.parse_counter(log, "rss_table_mismatches") == 0
    assert 0.98 * swaps <= check.swaps <= swaps
    assert 0.98 * unswaps <= check.unswaps <= unswaps


@pytest.mark.integration
@pytest.mark.slow
def test_the_small_configurations_reach_every_table_path(
    traces: Traces,
) -> None:
    """Unswaps, re-swaps and epoch resets happen; the default has none."""
    for name in ("evicting", "crowded"):
        trace, log = traces[name]
        check = rrs_trace.check_trace(trace)
        assert check.unswaps > 0
        assert check.resets > 0
        assert rrs_trace.parse_counter(log, "rss_num_reswaps") > 0
    default = rrs_trace.check_trace(traces["default"][0])
    assert default.unswaps == 0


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
    assert PAPER_SWAP_NS <= mean <= 1.8 * PAPER_SWAP_NS


@pytest.mark.integration
@pytest.mark.slow
def test_a_swap_activates_each_of_its_rows_a_few_times(traces: Traces) -> None:
    """The latent activations a swap adds to a row are counted and small."""
    counts = []
    for trace, _ in traces.values():
        counts += [
            a for pair in rrs_trace.swap_activations(trace) for a in pair
        ]
    assert len(counts) >= 10
    assert min(counts) >= 1
    assert max(counts) <= 8
