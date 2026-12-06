"""The DREAM-C trace checker accepts a good log and names each defect."""

from pathlib import Path
from typing import Callable, List

import pytest

from leakyhammer import dream_trace

CONFIG = (
    "[Ramulator::DREAM] config: grouping=random threshold=3 "
    "vertical_sharing=1 ranks(=sub-channels)=1 banks_per_subch=2 "
    "dct_entries_per_subch=16 reset_period_ns=32000000 rmaq_entries=2 "
    "rmaq_age_clk=100 tck_ps=625 ndrfmab=448 clk_per_entry_reset=50 seed=42"
)
MASKS = "[Ramulator::DREAM]   rank=0: 5 9"


def act(row: int, idx: int, count: int, clk: int, bank: int = 0) -> str:
    """Returns an activation line."""
    return (
        f"[Ramulator::DREAM] ACT rank=0 bank={bank} row={row} idx={idx} "
        f"count={count} clk={clk}"
    )


def hit(
    row: int, idx: int, clk: int, drfm: int = 1, kind: str = "T_TH hit"
) -> str:
    """Returns a round line (or a skip line for kind "RMAQ skip")."""
    tail = f" -> issuing {drfm} DRFMab" if kind == "T_TH hit" else ""
    return (
        f"[Ramulator::DREAM] {kind}: rank=0 bank_in_rank=0 row={row} "
        f"dct_idx={idx} clk={clk}{tail}"
    )


@pytest.fixture
def check(tmp_path: Path) -> Callable[[List[str]], dream_trace.TraceCheck]:
    """Returns a function that writes a log from lines and replays it."""

    def run(lines: List[str]) -> dream_trace.TraceCheck:
        log = tmp_path / "sim.log"
        log.write_text("\n".join([CONFIG, MASKS, *lines]) + "\n")
        return dream_trace.check_trace(dream_trace.parse_trace(log))

    return run


# Row 3 of bank 0 has mask 5, so it is counted in entry 6.
GOOD = [
    act(3, 6, 0, 1),
    act(3, 6, 1, 2),
    act(3, 6, 2, 3),
    act(3, 6, 3, 4),
    hit(3, 6, 4),
    act(3, 6, 1, 5),
]


@pytest.mark.unit
def test_a_correct_log_has_no_violation(check: Callable) -> None:
    """Counting to the threshold, a round, and a restart at 1 are accepted."""
    result = check(GOOD)
    assert result.violations == []
    assert (result.acts, result.hits, result.desyncs) == (5, 1, 0)


@pytest.mark.unit
def test_a_wrong_grouping_is_reported(check: Callable) -> None:
    """An activation counted in the wrong entry is a violation."""
    result = check([act(3, 7, 0, 1)])
    assert any("grouping function gives 6" in v for v in result.violations)


@pytest.mark.unit
def test_a_count_above_the_threshold_is_reported(check: Callable) -> None:
    """A counter that passes the threshold without a round is a violation."""
    result = check([act(3, 6, 4, 1)])
    assert any("above the threshold" in v for v in result.violations)


@pytest.mark.unit
def test_a_wrong_number_of_drfm_commands_is_reported(check: Callable) -> None:
    """A round must issue as many DRFMab as the sharing factor."""
    result = check([*GOOD[:4], hit(3, 6, 4, drfm=2)])
    assert any("issued 2 DRFMab" in v for v in result.violations)


@pytest.mark.unit
def test_a_lost_line_is_a_desync_and_not_a_violation(check: Callable) -> None:
    """A missing activation line shows as a jumped count, not a violation."""
    result = check([act(3, 6, 0, 1), act(3, 6, 2, 3)])
    assert (result.violations, result.desyncs) == ([], 1)


@pytest.mark.unit
def test_resets_must_follow_the_cadence_and_the_order(check: Callable) -> None:
    """Entries reset one per interval, in order; other spacing is reported."""
    reset = "[Ramulator::DREAM] RESET rank=0 idx={} clk={}"
    assert check([reset.format(0, 50), reset.format(1, 100)]).violations == []
    late = check([reset.format(0, 50), reset.format(1, 120)])
    assert any("cadence" in v for v in late.violations)
    skipped = check([reset.format(0, 50), reset.format(3, 100)])
    assert any("cadence" in v for v in skipped.violations)
    early = check([reset.format(0, 40)])
    assert any("first reset" in v for v in early.violations)


@pytest.mark.unit
def test_a_group_mitigated_twice_within_the_rate_limit_is_reported(
    check: Callable,
) -> None:
    """The second round of an entry inside the window must be a skip."""
    again = [act(3, 6, 3, 20), hit(3, 6, 20)]
    assert any("rate limit" in v for v in check(GOOD + again).violations)
    skipped = [act(3, 6, 3, 20), hit(3, 6, 20, kind="RMAQ skip")]
    assert check(GOOD + skipped).violations == []
    late = [act(3, 6, 3, 300), hit(3, 6, 300)]
    assert check(GOOD + late).violations == []


@pytest.mark.unit
def test_a_skip_without_a_recent_round_is_reported(check: Callable) -> None:
    """A skip for a group nothing mitigated recently is a violation."""
    result = check([act(3, 6, 3, 20), hit(3, 6, 20, kind="RMAQ skip")])
    assert any("skipped though" in v for v in result.violations)


@pytest.mark.unit
def test_a_log_without_a_config_line_is_rejected(tmp_path: Path) -> None:
    """A log from a run with debug off has nothing to replay."""
    log = tmp_path / "sim.log"
    log.write_text("nothing here\n")
    with pytest.raises(ValueError, match="no DREAM config line"):
        dream_trace.parse_trace(log)
