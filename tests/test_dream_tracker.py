"""DREAM-C's counting logic against the paper, activation by activation."""

import subprocess
from pathlib import Path
from typing import Callable, List

import pytest

from leakyhammer import paths

HARNESS = Path(__file__).parent / "harness" / "dream_tracker.cc"
PLUGIN_SRC = paths.PLUGIN_SRC_DIR

Driver = Callable[..., List[List[str]]]


@pytest.fixture(scope="module")
def harness_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Compiles the tracker harness once."""
    out = tmp_path_factory.mktemp("dream") / "harness"
    subprocess.run(
        [
            "g++",
            "-std=c++17",
            "-O1",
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
    """Returns a function that runs a script and returns its split output."""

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
    threshold: int = 5,
    sharing: int = 1,
    grouping: str = "random",
    seed: int = 42,
    rmaq: int = 0,
    age: int = 1000,
    reset_clk: int = 10**9,
    ranks: int = 2,
    banks: int = 32,
    rows: int = 1024,
) -> str:
    """Returns the harness line that builds a tracker."""
    return (
        f"init {ranks} {banks} {rows} {threshold} {sharing} {grouping} {seed} "
        f"{rmaq} {age} {reset_clk}"
    )


@pytest.mark.integration
def test_a_round_starts_at_the_threshold_and_restarts_the_counter_at_one(
    drive: Driver,
) -> None:
    """With T_TH=5, rounds fall on the 6th, 11th, 16th... activation."""
    out = drive([init(threshold=5)] + [f"act 0 0 7 {i}" for i in range(1, 17)])
    actions = [line[3] for line in out]
    rounds = [i + 1 for i, a in enumerate(actions) if a == "mitigate"]
    assert rounds == [6, 11, 16]
    assert [int(line[2]) for line in out[:7]] == [0, 1, 2, 3, 4, 5, 1]


@pytest.mark.integration
def test_one_counter_is_shared_by_one_row_of_every_bank(drive: Driver) -> None:
    """A gang is 32 rows, one per bank: one activation each fills a counter."""
    masks = [f"mask 0 {b} 0" for b in range(32)]
    out = drive([init(threshold=100, rows=64), *masks])
    values = [int(line[1]) for line in out]
    # Row (target ^ mask) of bank b lands in entry "target", whatever the bank.
    target = 9
    script = [init(threshold=100, rows=64)]
    script += [f"act 0 {b} {target ^ values[b]} {b}" for b in range(32)]
    script += ["count 0 9", "count 1 9"]
    out = drive(script)
    assert {line[1] for line in out[:32]} == {"9"}
    assert [int(line[2]) for line in out[:32]] == list(range(32))
    assert out[-2] == ["count", "32"]
    assert out[-1] == ["count", "0"]


@pytest.mark.integration
def test_each_entry_covers_exactly_one_row_of_each_bank(drive: Driver) -> None:
    """The grouping is a permutation per bank: a gang has a row of each bank."""
    rows = 256
    script = [init(rows=rows, ranks=1)]
    script += [f"index 0 {b} {r}" for b in range(32) for r in range(rows)]
    out = drive(script)
    for b in range(32):
        indices = [int(line[1]) for line in out[b * rows : (b + 1) * rows]]
        assert sorted(indices) == list(range(rows))


@pytest.mark.integration
def test_banks_use_different_masks_and_a_seed_fixes_them(drive: Driver) -> None:
    """Masks differ across banks, repeat for a seed and change with it."""
    asks = [f"mask 0 {b} 0" for b in range(32)]
    first = drive([init(rows=65536), *asks])
    again = drive([init(rows=65536), *asks])
    other = drive([init(rows=65536, seed=7), *asks])
    assert first == again
    assert first != other
    assert len({line[1] for line in first}) > 28


@pytest.mark.integration
def test_set_associative_grouping_indexes_by_row(drive: Driver) -> None:
    """Without a mask the same row of 32 banks shares an entry and fills it."""
    script = [init(threshold=100, grouping="set_assoc")]
    script += [f"act 0 {b} 12 {b}" for b in range(32)] + ["count 0 12"]
    out = drive(script)
    assert out[-1] == ["count", "32"]


@pytest.mark.integration
def test_vertical_sharing_puts_k_rows_of_each_bank_in_an_entry(
    drive: Driver,
) -> None:
    """With k=4 a gang holds 4 rows per bank, from 4 different masks."""
    rows, k = 256, 4
    script = [init(rows=rows, sharing=k, ranks=1)]
    script += [f"mask 0 0 {s}" for s in range(k)]
    script += [f"index 0 0 {r}" for r in range(rows)]
    out = drive(script)
    masks = [int(line[1]) for line in out[:k]]
    assert len(set(masks)) == k
    indices = [int(line[1]) for line in out[k:]]
    for entry in range(rows // k):
        assert indices.count(entry) == k


@pytest.mark.integration
def test_entries_reset_in_order_one_per_rank_each_interval(
    drive: Driver,
) -> None:
    """Every entry resets once per period: entry i at (i+1) intervals."""
    out = drive([init(rows=8, reset_clk=100), "advance 350", "advance 800"])
    resets = [(int(line[1]), int(line[2])) for line in out]
    assert resets[:6] == [(0, 0), (1, 0), (0, 1), (1, 1), (0, 2), (1, 2)]
    assert len(resets) == 16
    assert [i for r, i in resets if r == 0] == [0, 1, 2, 3, 4, 5, 6, 7]


@pytest.mark.integration
def test_a_reset_restarts_a_counter_from_zero(drive: Driver) -> None:
    """An entry reset between two activations counts the second from 0."""
    script = [
        init(threshold=5, rows=8, reset_clk=100, ranks=1, grouping="set_assoc")
    ]
    script += ["act 0 0 0 1", "act 0 0 0 2", "advance 100", "act 0 0 0 101"]
    out = drive(script)
    assert [int(line[2]) for line in out if line[0] == "act"] == [0, 1, 0]


@pytest.mark.integration
def test_a_group_is_not_mitigated_twice_within_the_rate_limit(
    drive: Driver,
) -> None:
    """A second round within the window is a skip that restarts the counter."""
    script = [init(threshold=2, rmaq=2, age=100, ranks=1, grouping="set_assoc")]
    # With T=2 a round falls on the 3rd activation, then on every 2nd.
    script += [f"act 0 0 3 {c}" for c in (1, 2, 3, 4, 5, 6, 7, 200, 201)]
    out = drive(script)
    assert [line[3] for line in out] == [
        "none",
        "none",
        "mitigate",
        "none",
        "skip",
        "none",
        "skip",
        "none",
        "mitigate",
    ]


@pytest.mark.integration
def test_the_rate_limit_queue_forgets_its_oldest_group_when_full(
    drive: Driver,
) -> None:
    """With 2 entries a third group evicts the first one."""
    script = [
        init(threshold=2, rmaq=2, age=10**6, ranks=1, grouping="set_assoc")
    ]
    clk = 0
    for row in (1, 2, 3, 1):
        for _ in range(3):
            clk += 1
            script.append(f"act 0 0 {row} {clk}")
    out = drive(script)
    assert [line[3] for line in out if line[3] != "none"] == ["mitigate"] * 4


@pytest.mark.integration
def test_without_a_rate_limit_every_round_mitigates(drive: Driver) -> None:
    """A queue of 0 entries disables the limit."""
    script = [init(threshold=2, rmaq=0, ranks=1, grouping="set_assoc")]
    script += [f"act 0 0 3 {c}" for c in range(1, 10)]
    out = drive(script)
    assert [line[3] for line in out].count("mitigate") == 4


@pytest.mark.integration
@pytest.mark.parametrize("sharing", [1, 4])
def test_the_gang_rows_are_the_rows_that_index_to_the_entry(
    drive: Driver, sharing: int
) -> None:
    """gang_row inverts index: every row it names counts in the entry asked."""
    rows, idx = 256, 17
    script = [init(rows=rows, sharing=sharing, ranks=1)]
    script += [
        f"gang 0 {b} {s} {idx}" for b in range(32) for s in range(sharing)
    ]
    gang = [int(line[1]) for line in drive(script)]
    for b in range(32):
        per_bank = gang[b * sharing : (b + 1) * sharing]
        assert len(set(per_bank)) == sharing
    check = [init(rows=rows, sharing=sharing, ranks=1)]
    for b in range(32):
        for s in range(sharing):
            row = gang[b * sharing + s]
            check.append(f"index 0 {b} {row}")
    indices = {line[1] for line in drive(check)}
    assert indices == {str(idx)}


@pytest.mark.integration
def test_a_banks_masks_differ_even_when_the_table_is_tiny(
    drive: Driver,
) -> None:
    """With 8 entries and 8 segments every mask must still be different.

    A random draw would repeat constantly in a table this small, so only the
    redraw of a repeated mask keeps the segments of a bank apart.
    """
    k = 8
    script = [init(rows=64, sharing=k, ranks=2)]
    script += [
        f"mask {r} {b} {s}"
        for r in range(2)
        for b in range(32)
        for s in range(k)
    ]
    masks = [int(line[1]) for line in drive(script)]
    for bank in range(64):
        assert len(set(masks[bank * k : (bank + 1) * k])) == k
