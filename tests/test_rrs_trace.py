"""The RRS trace checker accepts a correct log and names each defect."""

from pathlib import Path
from typing import Callable, List

import pytest

from leakyhammer import rrs_trace

CONFIG = (
    "[Ramulator::RRS] config: hrt_entries=2 rit_entries=4 threshold=3 "
    "rows=100 banks=2 bursts_per_row=1 reset_clk=1000 tck_ps=625"
)


def act(
    row: int,
    count: int,
    clk: int,
    spill: int = 0,
    bank: int = 0,
    phys: int = -1,
) -> str:
    """Returns an activation line; "phys" is the row opened, default "row"."""
    return (
        f"[Ramulator::RRS] ACT bank={bank} row={row} "
        f"phys={row if phys < 0 else phys} count={count} "
        f"spill={spill} clk={clk}"
    )


def swap(src: int, dst: int, clk: int, bank: int = 0) -> str:
    """Returns a swap line."""
    return f"[Ramulator::RRS] SWAP bank={bank} src={src} dst={dst} clk={clk}"


def rit(kind: str, a: int, b: int, clk: int, bank: int = 0) -> str:
    """Returns a table-change line; "kind" is "INSERT" or "REMOVE"."""
    return f"[Ramulator::RRS] RIT-{kind} bank={bank} a={a} b={b} clk={clk}"


def io(row: int, count: int = 1, act: int = 2, bank: int = 0) -> str:
    """Returns the per-row traffic line of a swap's episode."""
    return (
        f"[Ramulator::RRS] SWAP-IO bank={bank} row={row} rd={count} "
        f"wr={count} act={act}"
    )


def end(cmds: int) -> str:
    """Returns the line that closes a swap episode."""
    return f"[Ramulator::RRS] SWAP-END start=10 last=20 cmds={cmds}"


# Row 7 reaches the threshold (3) and is swapped with row 50.
GOOD = [
    act(7, 1, 1),
    act(7, 2, 2),
    act(7, 3, 3),
    swap(7, 50, 3),
    rit("INSERT", 7, 50, 3),
    io(7),
    io(50),
    end(4),
]


@pytest.fixture
def check(tmp_path: Path) -> Callable[[List[str]], rrs_trace.TraceCheck]:
    """Returns a function that writes a log from lines and replays it."""

    def run(lines: List[str]) -> rrs_trace.TraceCheck:
        log = tmp_path / "sim.log"
        log.write_text("\n".join([CONFIG, *lines]) + "\n")
        return rrs_trace.check_trace(rrs_trace.parse_trace(log))

    return run


@pytest.mark.unit
def test_a_correct_log_has_no_violation(check: Callable) -> None:
    """Counting to the threshold, a swap and its table entry are accepted."""
    result = check(GOOD)
    assert result.violations == []
    assert (result.acts, result.swaps, result.unswaps) == (3, 1, 0)


@pytest.mark.unit
def test_a_swap_with_no_row_at_the_threshold_is_reported(
    check: Callable,
) -> None:
    """A swap that no multiple-of-threshold activation caused is a violation."""
    result = check([act(7, 1, 1), swap(7, 50, 1)])
    assert any("multiple of 3" in v for v in result.violations)


@pytest.mark.unit
def test_a_destination_the_tracker_holds_is_reported(
    check: Callable,
) -> None:
    """A new swap's destination must not be a tracked row."""
    log = [act(9, 1, 1), act(7, 1, 2), act(7, 2, 3), act(7, 3, 4)]
    result = check([*log, swap(7, 9, 4)])
    assert any("tracker or the table holds" in v for v in result.violations)


@pytest.mark.unit
def test_a_destination_outside_the_bank_is_reported(check: Callable) -> None:
    """Rows are numbered below the bank's row count."""
    result = check([*GOOD[:3], swap(7, 100, 3)])
    assert any("swap of rows 7 and 100" in v for v in result.violations)


@pytest.mark.unit
def test_a_table_pair_the_swap_did_not_make_is_reported(
    check: Callable,
) -> None:
    """The table must hold the pair that the data movement made."""
    log = [*GOOD[:4], rit("INSERT", 7, 51, 3)]
    assert any("matches no swap" in v for v in check(log).violations)


@pytest.mark.unit
def test_removing_a_pair_the_table_lacks_is_reported(
    check: Callable,
) -> None:
    """Only a pair in the table can be removed, and both halves go."""
    assert check([*GOOD, rit("REMOVE", 7, 50, 4)]).violations == []
    result = check([*GOOD, rit("REMOVE", 7, 51, 4)])
    assert any("not in the table" in v for v in result.violations)


@pytest.mark.unit
def test_swapping_a_held_pair_again_is_an_unswap(check: Callable) -> None:
    """A swap of two rows the table already pairs undoes the pair."""
    log = [*GOOD, act(7, 4, 5), act(7, 5, 6), act(7, 6, 7), swap(7, 50, 7)]
    result = check(log)
    assert (result.swaps, result.unswaps) == (1, 1)


@pytest.mark.unit
def test_a_table_over_its_capacity_is_reported(check: Callable) -> None:
    """A third pair does not fit a 4-entry table."""
    log: List[str] = []
    for i, row in enumerate((7, 8, 9)):
        base = 10 * (i + 1)
        log += [
            act(row, 1, base),
            act(row, 2, base + 1),
            act(row, 3, base + 2),
            swap(row, 60 + i, base + 2),
            rit("INSERT", row, 60 + i, base + 2),
        ]
    assert any("over its capacity" in v for v in check(log).violations)


@pytest.mark.unit
def test_too_few_swap_commands_are_reported(check: Callable) -> None:
    """Moving two rows each way takes at least four bursts per swap."""
    log = [
        *GOOD[:5],
        act(9, 1, 20, bank=1),
        act(9, 2, 21, bank=1),
        act(9, 3, 22, bank=1),
        swap(9, 61, 22, bank=1),
        swap(8, 62, 22, bank=1),
        swap(6, 63, 22, bank=1),
        end(1),
    ]
    assert any("swap bursts" in v for v in check(log).violations)


@pytest.mark.unit
def test_a_reset_off_the_epoch_grid_is_reported(check: Callable) -> None:
    """Epochs are a fixed length, and a reset clears the tracker."""
    assert check(["[Ramulator::RRS] RESET clk=1000"]).violations == []
    result = check(["[Ramulator::RRS] RESET clk=1001"])
    assert any("not a multiple" in v for v in result.violations)


@pytest.mark.unit
def test_the_tracker_replays_misra_gries_replacement(check: Callable) -> None:
    """A full tracker replaces an entry at the spillover count, else spills."""
    log = [
        act(1, 1, 1),
        act(2, 1, 2),
        act(3, 0, 3, spill=1),
        act(3, 2, 4, spill=1),
    ]
    result = check(log)
    assert (result.violations, result.desyncs) == ([], 0)


@pytest.mark.unit
def test_a_count_the_model_cannot_reach_is_a_desync(check: Callable) -> None:
    """A lost line shows as a count that differs from the replay's."""
    result = check([act(1, 1, 1), act(1, 5, 2)])
    assert (result.violations, result.desyncs) == ([], 1)


@pytest.mark.unit
def test_a_log_without_a_config_line_is_rejected(tmp_path: Path) -> None:
    """A log from a run with debug off has nothing to replay."""
    log = tmp_path / "sim.log"
    log.write_text("nothing\n")
    with pytest.raises(ValueError, match="no RRS config line"):
        rrs_trace.parse_trace(log)


@pytest.mark.unit
def test_after_undoing_a_hot_rows_pair_its_home_is_swapped_on(
    check: Callable,
) -> None:
    """Row 7 hot at 50 (pair 7<->50): undo it, then move row 7, not row 50."""
    base = [
        *GOOD,
        "[Ramulator::RRS] RESET clk=1000",
        act(7, 1, 1001, phys=50),
        act(7, 2, 1002, phys=50),
        act(7, 3, 1003, phys=50),
        swap(50, 7, 1003),
        rit("REMOVE", 50, 7, 1003),
    ]
    right = [*base, swap(7, 60, 1003), rit("INSERT", 7, 60, 1003)]
    wrong = [*base, swap(50, 60, 1003), rit("INSERT", 50, 60, 1003)]
    assert check(right).violations == []
    assert any("not its partner" in v for v in check(wrong).violations)


@pytest.mark.unit
def test_the_tracker_must_count_the_row_the_program_addressed(
    check: Callable,
) -> None:
    """With 7 and 50 swapped, physical row 50 serves program row 7."""
    right = [*GOOD, act(7, 4, 5, phys=50)]
    assert check(right).violations == []
    wrong = [*GOOD, act(50, 1, 5, phys=50)]
    assert any("tracker counted row 50" in v for v in check(wrong).violations)


@pytest.mark.unit
def test_swap_traffic_must_read_and_write_exactly_the_rows_swapped(
    check: Callable,
) -> None:
    """Each swapped row is read and written once per swap; others not at all."""
    base = GOOD[:5]
    assert check([*base, io(7), io(50), end(4)]).violations == []
    wrong_row = check([*base, io(7), io(51), end(4)])
    assert any("row 50 in bank 0" in v for v in wrong_row.violations)
    assert any("no swap moved" in v for v in wrong_row.violations)
    twice = check([*base, io(7, count=2), io(50), end(4)])
    assert any("row 7 in bank 0" in v for v in twice.violations)
    missing = check([*base, io(7), end(4)])
    assert any("row 50 in bank 0" in v for v in missing.violations)
