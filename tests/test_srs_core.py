"""SRS's tracker, permutation table and lazy place-back against the paper."""

import subprocess
from pathlib import Path
from typing import Callable, List

import pytest

from leakyhammer import paths

HARNESS = Path(__file__).parent / "harness" / "srs_core.cc"
PLUGIN_SRC = paths.REPO_ROOT / "gem5/ext/ramulator2/ramulator2/src"

Driver = Callable[[List[str]], List[List[str]]]


@pytest.fixture(scope="module")
def harness_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Compiles the core harness once."""
    out = tmp_path_factory.mktemp("srs") / "harness"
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
            input="\n".join(script) + "\n",
            capture_output=True,
            text=True,
            check=True,
        )
        return [line.split() for line in done.stdout.splitlines()]

    return run


def init(
    rows: int = 1000,
    hrt: int = 100,
    rit: int = 40,
    threshold: int = 3,
    seed: int = 5,
    banks: int = 2,
) -> str:
    """Returns the harness line that builds a core."""
    return f"init {banks} {rows} {hrt} {rit} {threshold} {seed}"


def hammer(row: int, times: int, bank: int = 0) -> List[str]:
    """Returns the script lines of "times" activations of one row."""
    return [f"act {bank} {row}"] * times


def swaps(out: List[List[str]]) -> List[List[str]]:
    """Returns the swap lines of an output."""
    return [line for line in out if line[0] == "swap"]


@pytest.mark.integration
def test_a_swap_starts_at_every_multiple_of_the_threshold(
    drive: Driver,
) -> None:
    """A row's count reaching T_S, 2 T_S, 3 T_S... each triggers a swap."""
    out = drive([init(threshold=4), *hammer(7, 13)])
    acts = [line for line in out if line[0] == "act"]
    assert [i + 1 for i, a in enumerate(acts) if a[3] == "1"] == [4, 8, 12]


@pytest.mark.integration
def test_a_row_hit_again_is_swapped_again_without_undoing_the_first(
    drive: Driver,
) -> None:
    """Swap-only: each trigger makes exactly one swap, none of them an undo."""
    script = [init(threshold=3)]
    first = drive([*script, *hammer(7, 3)])
    assert len(swaps(first)) == 1
    out = drive([*script, *hammer(7, 3)])
    # The hot row lives elsewhere now; hammering its new place swaps it again.
    new_place = int(next(line[3] for line in out if line[0] == "swap"))
    full = drive([*script, *hammer(7, 3), *hammer(new_place, 3)])
    sw = swaps(full)
    assert len(sw) == 2
    assert all(s[4] == "0" for s in sw)
    # The second swap does not involve the first partner's old place (row 7's
    # home) except as the partner of the first.
    assert sw[1][2] == str(new_place)


@pytest.mark.integration
def test_the_papers_example_of_a_second_swap_makes_a_three_row_chain(
    drive: Driver,
) -> None:
    """A swapped with B, then A (now at B) with C: A at C, C at B, B at A."""
    script = [init(threshold=3), *hammer(10, 3)]
    out = drive(script)
    b = int(next(line[3] for line in out if line[0] == "swap"))
    # Row 10 (A) is now at physical row b. Hammer that physical row.
    out = drive([*script, *hammer(b, 3)])
    c = int(swaps(out)[1][3])
    out = drive(
        [
            *script,
            *hammer(b, 3),
            "phys 0 10",
            f"phys 0 {c}",
            f"phys 0 {b}",
            "logi 0 10",
        ]
    )
    answers = [line for line in out if line[0] in ("phys", "logi")]
    assert int(answers[0][1]) == c  # A is where C was
    assert int(answers[1][1]) == b  # C is where B was
    assert int(answers[2][1]) == 10  # B is where A was
    assert int(answers[3][1]) == b  # physical row 10 holds B's data


@pytest.mark.integration
def test_the_table_stays_a_permutation_through_many_swaps(
    drive: Driver,
) -> None:
    """Logical to physical and back is the identity for every row touched."""
    script = [init(rows=200, threshold=2, rit=400, hrt=200)]
    rows = list(range(0, 60, 3))
    for _ in range(30):
        script += [f"act 0 {r}" for r in rows]
    script += [f"phys 0 {r}" for r in range(200)]
    out = drive(script)
    phys = [int(line[1]) for line in out if line[0] == "phys"]
    assert sorted(phys) == list(range(200))
    script2 = script[:-200] + [f"phys 0 {r}" for r in range(200)]
    script2 += [f"logi 0 {p}" for p in range(200)]
    out = drive(script2)
    p = [int(line[1]) for line in out if line[0] == "phys"]
    q = [int(line[1]) for line in out if line[0] == "logi"]
    assert all(q[p[r]] == r for r in range(200))


@pytest.mark.integration
def test_entries_a_swap_touches_are_locked_until_the_epoch_ends(
    drive: Driver,
) -> None:
    """Both rows of a swap are locked; a new epoch unlocks them."""
    out = drive(
        [init(threshold=3), *hammer(10, 3), "lock 0 10", "epoch", "lock 0 10"]
    )
    locks = [line for line in out if line[0] == "lock"]
    assert [line[1] for line in locks] == ["1", "0"]


@pytest.mark.integration
def test_the_partner_is_never_the_row_itself_tracked_or_displaced(
    drive: Driver,
) -> None:
    """No partner is the swapped row or out of range, over many swaps."""
    rows = 300
    script = [init(rows=rows, threshold=2, hrt=50, rit=2000, seed=11)]
    for i in range(400):
        script += [f"act 0 {i % 40}"] * 2
    out = drive(script)
    for line in swaps(out):
        a, b = int(line[2]), int(line[3])
        assert 0 <= b < rows and a != b


@pytest.mark.integration
def test_the_tracker_replaces_an_entry_at_the_spillover_count_or_spills(
    drive: Driver,
) -> None:
    """A full tracker replaces the entry at the spillover count, else spills."""
    out = drive(
        [init(hrt=2, threshold=100), "act 0 1", "act 0 2", "act 0 3", "act 0 3"]
    )
    acts = [line for line in out if line[0] == "act"]
    assert [a[1:3] for a in acts] == [
        ["1", "0"],
        ["1", "0"],
        ["0", "1"],
        ["2", "1"],
    ]


@pytest.mark.integration
def test_a_swap_with_no_room_first_places_back_an_unlocked_entry(
    drive: Driver,
) -> None:
    """With the real table full of previous-epoch entries, a swap makes room."""
    # Capacity 2 real entries (rit 4): one swap fills it.
    script = [
        init(threshold=2, rit=4, rows=500, hrt=50),
        *hammer(10, 2),
        "epoch",
    ]
    script += hammer(20, 2)
    out = drive(script)
    sw = swaps(out)
    assert len(sw) == 3
    assert sw[1][4] == "1"  # the place-back came first
    assert sw[2][4] == "0"


@pytest.mark.integration
def test_a_swap_with_no_room_and_nothing_unlocked_is_an_error(
    drive: Driver,
) -> None:
    """A table of only locked entries cannot take a swap and says so."""
    script = [
        init(threshold=2, rit=4, rows=500, hrt=50),
        *hammer(10, 2),
        *hammer(20, 2),
    ]
    out = drive(script)
    assert any(line[0] == "error" for line in out)


@pytest.mark.integration
def test_the_lazy_place_back_moves_one_previous_epoch_entry_per_bank_per_call(
    drive: Driver,
) -> None:
    """Each call restores one unlocked row of each bank that has one."""
    script = [init(threshold=2, rit=40, rows=500, hrt=50)]
    script += hammer(10, 2, bank=0) + hammer(20, 2, bank=1)
    script += ["lazy"]  # nothing is unlocked yet
    script += ["epoch", "lazy"]
    out = drive(script)
    placebacks = [line for line in out if line[0] == "swap" and line[4] == "1"]
    assert len(placebacks) == 2
    assert {line[1] for line in placebacks} == {"0", "1"}


@pytest.mark.integration
def test_lazy_place_back_eventually_restores_every_row(drive: Driver) -> None:
    """After an epoch and enough calls every displaced row is home again."""
    script = [init(rows=300, threshold=2, rit=200, hrt=100)]
    for i in range(30):
        script += hammer(i, 2)
    script += ["epoch"] + ["lazy"] * 80
    script += ["disp 0"]
    out = drive(script)
    assert out[-1] == ["disp", "0"]


@pytest.mark.integration
def test_the_table_never_exceeds_its_capacity(drive: Driver) -> None:
    """Displaced rows stay within half the table (the real half)."""
    script = [init(rows=2000, threshold=2, rit=20, hrt=500, banks=1)]
    for i in range(300):
        script += hammer(i, 2, bank=0)
        if i % 5 == 4:
            script += ["epoch", "lazy"]
        script += ["disp 0"]
    out = drive(script)
    assert max(int(line[1]) for line in out if line[0] == "disp") <= 10
