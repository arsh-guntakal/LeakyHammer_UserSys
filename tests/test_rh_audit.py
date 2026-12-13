"""The RowHammer auditor counts unmitigated activations and victim exposure."""

import subprocess
from pathlib import Path
from typing import Callable, List

import pytest

from leakyhammer import paths

HARNESS = Path(__file__).parent / "harness" / "rh_audit.cc"
PLUGIN_SRC = paths.PLUGIN_SRC_DIR

Driver = Callable[[List[str]], List[List[str]]]


@pytest.fixture(scope="module")
def harness_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Compiles the auditor harness once."""
    out = tmp_path_factory.mktemp("audit") / "harness"
    subprocess.run(
        [
            "g++",
            "-std=c++17",
            "-O2",
            f"-I{PLUGIN_SRC}",
            str(HARNESS),
            "-o",
            str(out),
        ],
        check=True,
    )
    return out


@pytest.fixture
def drive(harness_bin: Path) -> Driver:
    """Returns a function that runs a script and returns its split lines."""

    def run(script: List[str]) -> List[List[str]]:
        done = subprocess.run(
            [str(harness_bin)],
            input="\n".join(["init 2", *script]) + "\n",
            capture_output=True,
            text=True,
            check=True,
        )
        return [line.split() for line in done.stdout.splitlines()]

    return run


@pytest.mark.integration
def test_activations_count_per_row_until_the_row_is_mitigated(
    drive: Driver,
) -> None:
    """A mitigation zeroes the aggressor's count and records what it was."""
    out = drive(["act 0 5"] * 7 + ["count 0 5", "mit 0 5", "count 0 5", "max"])
    assert out[0] == ["count", "7"]
    assert out[1] == ["count", "0"]
    assert out[2][1:4] == ["7", "7", "7"]


@pytest.mark.integration
def test_a_victims_exposure_is_the_sum_of_its_two_neighbors(
    drive: Driver,
) -> None:
    """Double-sided hammering adds the two aggressors' counts on a victim."""
    out = drive(["act 0 10"] * 3 + ["act 0 12"] * 4 + ["exposure 0 11", "max"])
    assert out[0] == ["exposure", "7"]
    assert out[1][2] == "7"


@pytest.mark.integration
def test_banks_and_windows_are_independent(drive: Driver) -> None:
    """Counts are per bank; a new refresh window clears every row."""
    out = drive(
        ["act 0 5"] * 3
        + ["act 1 5"] * 2
        + ["count 0 5", "count 1 5", "window", "count 0 5", "max"]
    )
    assert [line[1] for line in out[:3]] == ["3", "2", "0"]
    assert out[3][1] == "3"


@pytest.mark.integration
def test_the_maximum_is_kept_after_a_mitigation(drive: Driver) -> None:
    """The peak is a record of the worst moment, not the present count."""
    out = drive(["act 0 5"] * 9 + ["mit 0 5"] + ["act 0 5"] * 2 + ["max"])
    assert out[0][1] == "9"
    assert out[0][3] == "9"


@pytest.mark.integration
def test_the_current_maximum_rises_and_falls_with_mitigations(
    drive: Driver,
) -> None:
    """The highest count falls to the runner-up when its row clears."""
    out = drive(
        ["act 0 5"] * 5
        + ["act 1 9"] * 3
        + ["cur", "mit 0 5", "cur", "act 1 9", "cur", "window", "cur", "max"]
    )
    assert [o for o in out if o[0] == "cur"] == [
        ["cur", "5"],
        ["cur", "3"],
        ["cur", "4"],
        ["cur", "0"],
    ]
    # The peak ever reached is unaffected by the fall.
    assert out[-1][1] == "5"
