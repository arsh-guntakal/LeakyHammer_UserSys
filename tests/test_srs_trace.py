"""The SRS trace checker accepts a correct log and names each defect."""

from pathlib import Path
from typing import Callable, List

import pytest

from leakyhammer import srs_trace

CONFIG = (
    "[Ramulator::SRS] config: hrt_entries=4 rit_entries=8 threshold=3 "
    "rows=100 banks=2 bursts_per_row=1 reset_clk=1000 lazy_clk=100 tck_ps=625"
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
        f"[Ramulator::SRS] ACT bank={bank} row={row} "
        f"phys={row if phys < 0 else phys} count={count} "
        f"spill={spill} clk={clk}"
    )


def swap(a: int, b: int, clk: int, kind: str = "swap", bank: int = 0) -> str:
    """Returns a swap line."""
    return (
        f"[Ramulator::SRS] SWAP bank={bank} a={a} b={b} kind={kind} clk={clk}"
    )


def table(logical: int, physical: int, clk: int, bank: int = 0) -> str:
    """Returns a table-change line; physical -1 removes the entry."""
    return (
        f"[Ramulator::SRS] MAP bank={bank} logical={logical} "
        f"physical={physical} clk={clk}"
    )


def io(row: int, count: int = 1, act: int = 1, bank: int = 0) -> str:
    """Returns the per-row traffic line of a swap's episode."""
    return (
        f"[Ramulator::SRS] SWAP-IO bank={bank} row={row} rd={count} "
        f"wr={count} act={act}"
    )


def end(cmds: int) -> str:
    """Returns the line that closes a swap episode."""
    return f"[Ramulator::SRS] SWAP-END start=10 last=20 cmds={cmds}"


# Row 7 reaches the threshold (3) and is swapped with row 50.
GOOD = [
    act(7, 1, 1),
    act(7, 2, 2),
    act(7, 3, 3),
    swap(7, 50, 3),
    table(7, 50, 3),
    table(50, 7, 3),
    io(7),
    io(50),
    end(4),
]


@pytest.fixture
def check(tmp_path: Path) -> Callable[[List[str]], srs_trace.TraceCheck]:
    """Returns a function that writes a log from lines and replays it."""

    def run(lines: List[str]) -> srs_trace.TraceCheck:
        log = tmp_path / "sim.log"
        log.write_text("\n".join([CONFIG, *lines]) + "\n")
        return srs_trace.check_trace(srs_trace.parse_trace(log))

    return run


@pytest.mark.unit
def test_a_correct_log_has_no_violation(check: Callable) -> None:
    """Counting to the threshold, a swap and its table entries are accepted."""
    result = check(GOOD)
    assert result.violations == []
    assert (result.acts, result.swaps, result.placebacks) == (3, 1, 0)


@pytest.mark.unit
def test_a_swap_with_no_row_at_the_threshold_is_reported(
    check: Callable,
) -> None:
    """A mitigation swap that no multiple-of-threshold activation caused."""
    result = check([act(7, 1, 1), swap(7, 50, 1)])
    assert any("multiple of 3" in v for v in result.violations)


@pytest.mark.unit
def test_a_partner_the_tracker_holds_is_reported(check: Callable) -> None:
    """A partner row that the tracker holds is not allowed."""
    log = [act(9, 1, 1), act(7, 1, 2), act(7, 2, 3), act(7, 3, 4)]
    result = check([*log, swap(7, 9, 4)])
    assert any("tracker or the table holds" in v for v in result.violations)


@pytest.mark.unit
def test_a_second_swap_of_the_moved_row_is_a_chain_not_an_undo(
    check: Callable,
) -> None:
    """Row 7 lives at 50; swapping 50 with 60 moves it on, a chain."""
    log = [
        *GOOD,
        act(7, 4, 5, phys=50),
        act(7, 5, 6, phys=50),
        act(7, 6, 7, phys=50),
        swap(50, 60, 7),
        table(7, 60, 7),
        table(60, 50, 7),
    ]
    result = check(log)
    assert result.violations == []
    assert (result.swaps, result.chained) == (2, 1)


@pytest.mark.unit
def test_a_table_entry_the_swap_did_not_make_is_reported(
    check: Callable,
) -> None:
    """The table must say what the data movement did."""
    log = [*GOOD[:4], table(7, 51, 3)]
    assert any("swaps put it at 50" in v for v in check(log).violations)


@pytest.mark.unit
def test_a_place_back_of_a_row_moved_this_epoch_is_reported(
    check: Callable,
) -> None:
    """Only a row last moved in a previous epoch may be placed back."""
    log = [*GOOD, swap(50, 7, 200, "placeback")]
    assert any("moved in this epoch" in v for v in check(log).violations)
    after = [
        *GOOD,
        "[Ramulator::SRS] RESET clk=1000",
        swap(50, 7, 1100, "placeback"),
        table(7, -1, 1100),
        table(50, -1, 1100),
    ]
    assert check(after).violations == []


@pytest.mark.unit
def test_a_place_back_off_the_lazy_period_is_reported(check: Callable) -> None:
    """Lazy place-backs fall on multiples of the period."""
    after = [
        *GOOD,
        "[Ramulator::SRS] RESET clk=1000",
        swap(50, 7, 1101, "placeback"),
    ]
    assert any("period" in v for v in check(after).violations)


@pytest.mark.unit
def test_a_table_over_its_capacity_is_reported(check: Callable) -> None:
    """The real half of an 8-entry table holds 4 displaced rows."""
    log: List[str] = []
    for i, row in enumerate((7, 8, 9)):
        base = 10 * (i + 1)
        log += [
            act(row, 1, base),
            act(row, 2, base + 1),
            act(row, 3, base + 2),
            swap(row, 60 + i, base + 2),
        ]
    assert any("over its capacity" in v for v in check(log).violations)


@pytest.mark.unit
def test_too_few_swap_bursts_are_reported(check: Callable) -> None:
    """Each swap moves at least four rows of bursts."""
    log = [*GOOD[:6]]
    for i, row in enumerate((8, 9, 10)):
        base = 10 * (i + 1)
        log += [
            act(row, 1, base, bank=1),
            act(row, 2, base + 1, bank=1),
            act(row, 3, base + 2, bank=1),
            swap(row, 70 + i, base + 2, bank=1),
        ]
    log.append(end(1))
    assert any("swap bursts" in v for v in check(log).violations)


@pytest.mark.unit
def test_a_reset_off_the_epoch_grid_is_reported(check: Callable) -> None:
    """Epochs are a fixed length."""
    assert check(["[Ramulator::SRS] RESET clk=1000"]).violations == []
    result = check(["[Ramulator::SRS] RESET clk=1001"])
    assert any("not a multiple" in v for v in result.violations)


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
    with pytest.raises(ValueError, match="no SRS config line"):
        srs_trace.parse_trace(log)


@pytest.mark.unit
def test_swap_traffic_must_read_and_write_exactly_the_rows_swapped(
    check: Callable,
) -> None:
    """Each swapped row is read and written once per swap; others not at all."""
    base = GOOD[:6]
    assert check([*base, io(7), io(50), end(4)]).violations == []
    wrong_row = check([*base, io(7), io(51), end(4)])
    assert any("row 50 in bank 0" in v for v in wrong_row.violations)
    assert any("no swap moved" in v for v in wrong_row.violations)
    twice = check([*base, io(7, count=2), io(50), end(4)])
    assert any("row 7 in bank 0" in v for v in twice.violations)
