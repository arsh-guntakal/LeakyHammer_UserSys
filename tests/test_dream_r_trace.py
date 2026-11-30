"""The DREAM-R trace checker accepts a correct log and names each defect."""

from pathlib import Path
from typing import Callable, List

import pytest

from leakyhammer import dream_r_trace

PARA = (
    "[Ramulator::DREAMR] config: tracker=para para_p_inv=10 mint_window=10 "
    "atm_threshold=2 rmaq_entries=0 rmaq_age_clk=100 ranks=1 bank_groups=2 "
    "banks_per_group=2 tck_ps=625 ndrfmsb=384 seed=1"
)
MINT = PARA.replace("tracker=para", "tracker=mint").replace(
    "mint_window=10", "mint_window=3"
)
MINT_QUEUE = MINT.replace("rmaq_entries=0", "rmaq_entries=2")


def act(bank: int, row: int, clk: int) -> str:
    """Returns an activation line (rank 0)."""
    return f"[Ramulator::DREAMR] ACT rank=0 bank={bank} row={row} clk={clk}"


def sample(bank: int, row: int, clk: int, kind: str = "implicit") -> str:
    """Returns a sample line."""
    return (
        f"[Ramulator::DREAMR] SAMPLE rank=0 bank={bank} row={row} "
        f"kind={kind} clk={clk}"
    )


def drfm(group: int, why: str, valid: int, clk: int) -> str:
    """Returns a round line."""
    return (
        f"[Ramulator::DREAMR] DRFM rank=0 group={group} reason={why} "
        f"valid={valid} clk={clk}"
    )


def skip(bank: int, row: int, clk: int) -> str:
    """Returns a skipped-sample line."""
    return (
        f"[Ramulator::DREAMR] RMAQ skip rank=0 bank={bank} row={row} clk={clk}"
    )


def checker(
    tmp_path: Path, config: str
) -> Callable[[List[str]], dream_r_trace.TraceCheck]:
    """Returns a function that writes a log under "config" and replays it."""

    def run(lines: List[str]) -> dream_r_trace.TraceCheck:
        log = tmp_path / "sim.log"
        log.write_text("\n".join([config, *lines]) + "\n")
        return dream_r_trace.check_trace(dream_r_trace.parse_trace(log))

    return run


# Banks 0 and 2 share index 0 (bank groups 0 and 1): one DRFMsb group.
PARA_GOOD = [
    act(0, 5, 1),
    sample(0, 5, 1),
    act(2, 6, 2),
    sample(2, 6, 2),
    act(0, 7, 3),
    drfm(0, "sample", 2, 3),
    sample(0, 7, 3),
]


@pytest.mark.unit
def test_a_correct_para_log_has_no_violation(tmp_path: Path) -> None:
    """The second sample in a group waits for a DRFMsb that takes both rows."""
    result = checker(tmp_path, PARA)(PARA_GOOD)
    assert result.violations == []
    assert (result.acts, result.rounds, result.desyncs) == (3, 1, 0)
    assert result.mean_valid == 2.0


@pytest.mark.unit
def test_a_sample_into_an_occupied_dar_is_reported(tmp_path: Path) -> None:
    """Sampling over a valid DAR without a DRFMsb first is a violation."""
    log = [act(0, 5, 1), sample(0, 5, 1), act(0, 7, 2), sample(0, 7, 2)]
    result = checker(tmp_path, PARA)(log)
    assert any("occupied DAR" in v for v in result.violations)


@pytest.mark.unit
def test_a_round_for_the_wrong_group_is_reported(tmp_path: Path) -> None:
    """A bank's round is for the group with its index in the bank group."""
    log = [act(1, 5, 1), sample(1, 5, 1), act(1, 7, 2), drfm(0, "sample", 1, 2)]
    assert any("group 0" in v for v in checker(tmp_path, PARA)(log).violations)


@pytest.mark.unit
def test_atm_fires_at_the_activation_past_the_threshold(tmp_path: Path) -> None:
    """With ATM-TH 2, the 3rd activation of the sampled row forces the round."""
    good = [
        act(0, 5, 1),
        sample(0, 5, 1),
        act(0, 5, 2),
        act(0, 5, 3),
        act(0, 5, 4),
        drfm(0, "atm", 1, 4),
    ]
    assert checker(tmp_path, PARA)(good).violations == []
    late = [*good[:5], act(0, 5, 5)]
    result = checker(tmp_path, PARA)(late)
    assert any("ATM threshold" in v for v in result.violations)


@pytest.mark.unit
def test_a_window_round_under_para_is_reported(tmp_path: Path) -> None:
    """Only MINT ends windows."""
    log = [act(0, 5, 1), drfm(0, "window", 0, 1)]
    assert any(
        "window round" in v for v in checker(tmp_path, PARA)(log).violations
    )


@pytest.mark.unit
def test_a_mint_window_with_one_held_row_ends_with_a_round(
    tmp_path: Path,
) -> None:
    """The row held in MC-SAR enters its DAR after the window's round."""
    log = [
        act(0, 1, 1),
        sample(0, 1, 1),
        act(0, 9, 2),
        act(0, 9, 3),
        act(0, 9, 4),
        act(0, 2, 5),
        sample(0, 2, 5, "mcsar"),
        act(0, 9, 6),
        act(0, 4, 7),
        drfm(0, "window", 1, 7),
        sample(0, 2, 7, "explicit"),
        act(0, 9, 8),
        act(0, 9, 9),
        sample(0, 9, 9, "mcsar"),
        act(0, 9, 10),
    ]
    result = checker(tmp_path, MINT)(log)
    assert result.violations == []
    assert result.desyncs == 0


@pytest.mark.unit
def test_holding_a_row_with_an_empty_dar_is_reported(tmp_path: Path) -> None:
    """MC-SAR is used only when the DAR is occupied."""
    log = [act(0, 1, 1), sample(0, 1, 1, "mcsar")]
    assert any("MC-SAR" in v for v in checker(tmp_path, MINT)(log).violations)


@pytest.mark.unit
def test_a_window_without_one_selection_is_a_desync(tmp_path: Path) -> None:
    """A MINT bank selects once per window; a window with none is a desync."""
    log = [act(0, 1, 1), act(0, 2, 2), act(0, 3, 3), act(0, 4, 4)]
    result = checker(tmp_path, MINT)(log)
    assert result.desyncs == 1


@pytest.mark.unit
def test_a_skip_needs_a_recent_sample_of_the_row(tmp_path: Path) -> None:
    """A skip for a row never sampled is counted as unexplained."""
    log = [act(0, 1, 1), skip(0, 1, 1)]
    assert checker(tmp_path, MINT_QUEUE)(log).unexplained_skips == 1
    held = [act(0, 1, 1), sample(0, 1, 1), act(0, 2, 2), skip(0, 1, 2)]
    assert checker(tmp_path, MINT_QUEUE)(held).unexplained_skips == 0


@pytest.mark.unit
def test_a_log_without_a_config_line_is_rejected(tmp_path: Path) -> None:
    """A log from a run with debug off has nothing to replay."""
    log = tmp_path / "sim.log"
    log.write_text("nothing\n")
    with pytest.raises(ValueError, match="no DREAMR config line"):
        dream_r_trace.parse_trace(log)
