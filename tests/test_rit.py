"""The row-indirection table that RRS (and the other row-swap defenses) use."""

import shutil
import subprocess
from pathlib import Path

import pytest

from leakyhammer import paths

HARNESS = Path(__file__).parent / "harness" / "rit.cc"
RAMULATOR_DIR = paths.GEM5_DIR / "ext" / "ramulator2" / "ramulator2"
SOURCE_DIR = RAMULATOR_DIR / "src"


@pytest.mark.regression
@pytest.mark.integration
@pytest.mark.slow
def test_asking_whether_an_absent_row_is_locked_adds_nothing(
    tmp_path: Path,
) -> None:
    """Asking about a row the table lacks reports "not locked" and adds no entry.

    Regression: "is_rit_locked" read the table with "operator[]", which inserts
    a default entry (destination row 0, unlocked) for a row it does not hold.
    The entry counted against the table's capacity and would have redirected
    the row's later accesses to row 0. No caller asked about an absent row, so
    results did not change, but any new caller would have corrupted the table.
    """
    compiler = shutil.which("g++-10")
    library = RAMULATOR_DIR / "libramulator.so"
    if compiler is None or not library.exists():
        pytest.skip("needs g++-10 (Ramulator is C++20) and a built Ramulator")
    binary = tmp_path / "rit"
    subprocess.run(
        [
            compiler,
            "-std=c++20",
            f"-I{SOURCE_DIR}",
            f"-I{RAMULATOR_DIR / 'ext' / 'spdlog' / 'include'}",
            f"-I{RAMULATOR_DIR / 'ext' / 'yaml-cpp' / 'include'}",
            f"-I{RAMULATOR_DIR / 'ext' / 'argparse' / 'include'}",
            str(HARNESS),
            str(SOURCE_DIR / "addr_mapper" / "impl" / "rit.cpp"),
            f"-L{RAMULATOR_DIR}",
            "-lramulator",
            f"-Wl,-rpath,{RAMULATOR_DIR}",
            "-o",
            str(binary),
        ],
        check=True,
    )
    out = subprocess.run(
        [str(binary)], check=True, capture_output=True, text=True
    ).stdout
    assert out.split() == ["0", "0"]
