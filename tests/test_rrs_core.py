"""RRS's tracker, symmetric table and swap decisions against the paper."""

import subprocess
from pathlib import Path
from typing import Callable, Iterator, List

import pytest

from leakyhammer import paths

HARNESS = Path(__file__).parent / "harness" / "rrs_core.cc"
PLUGIN_SRC = paths.PLUGIN_SRC_DIR


@pytest.fixture(scope="module")
def harness_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Compiles the core harness once."""
    out = tmp_path_factory.mktemp("rrs") / "harness"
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


class Session:
    """A running harness that a test talks to one command at a time."""

    def __init__(self: "Session", binary: Path) -> None:
        """Starts the harness."""
        self._process = subprocess.Popen(
            [str(binary)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            bufsize=1,
        )

    def ask(self: "Session", line: str) -> List[List[str]]:
        """Sends a command and returns its output lines, split."""
        assert self._process.stdin and self._process.stdout
        self._process.stdin.write(line + "\nping\n")
        self._process.stdin.flush()
        lines: List[List[str]] = []
        while True:
            got = self._process.stdout.readline().split()
            if got == ["pong"]:
                return lines
            lines.append(got)

    def close(self: "Session") -> None:
        """Stops the harness."""
        self._process.terminate()
        self._process.wait()


@pytest.fixture
def session(harness_bin: Path) -> Iterator[Callable[[], Session]]:
    """Returns a function that starts a session; all are stopped afterwards."""
    started: List[Session] = []

    def start() -> Session:
        started.append(Session(harness_bin))
        return started[-1]

    yield start
    for each in started:
        each.close()


def init(
    rows: int = 1000,
    hrt: int = 100,
    rit: int = 40,
    threshold: int = 3,
    banks: int = 2,
) -> str:
    """Returns the harness line that builds a core."""
    return f"init {banks} {rows} {hrt} {rit} {threshold}"


def hot_place(s: Session, row: int) -> str:
    """Returns the physical row where the program's row "row" is served."""
    partner = s.ask(f"partner 0 {row}")[0][1]
    return row if partner == "-1" else partner


def hammer(s: Session, row: int, times: int) -> List[List[str]]:
    """Activates the program's row "times" times, following it as it moves."""
    out: List[List[str]] = []
    for _ in range(times):
        out += s.ask(f"act 0 {hot_place(s, row)}")
    return out


def steps(out: List[List[str]], kind: str) -> List[List[str]]:
    """Returns the steps of one kind (swap, insert or remove)."""
    return [line for line in out if line[0] == kind]


@pytest.mark.integration
def test_a_swap_starts_at_every_multiple_of_the_threshold(
    session: Callable[[], Session],
) -> None:
    """Following one row, it triggers at activations 3, 6, 9 and 12."""
    s = session()
    s.ask(init())
    triggered = []
    for _ in range(12):
        out = s.ask(f"act 0 {hot_place(s, 10)}")
        triggered.append(out[0][3] == "1")
    assert [i + 1 for i, hit in enumerate(triggered) if hit] == [3, 6, 9, 12]


@pytest.mark.integration
def test_a_first_swap_swaps_the_row_and_records_the_pair(
    session: Callable[[], Session],
) -> None:
    """A first swap is one swap and one table insert, both locked."""
    s = session()
    s.ask(init())
    out = hammer(s, 10, 3)
    assert [line[0] for line in out if line[0] != "act"] == ["swap", "insert"]
    swap = steps(out, "swap")[0]
    assert swap[2] == "10" and swap[4] == "0"
    partner = swap[3]
    assert s.ask("partner 0 10")[0][1] == partner
    assert s.ask(f"partner 0 {partner}")[0][1] == "10"
    assert s.ask("locked 0 10")[0][1] == "1"


@pytest.mark.integration
def test_a_row_swapped_this_epoch_moves_on_with_its_partner(
    session: Callable[[], Session],
) -> None:
    """A second trigger in the epoch replaces the pair with two new ones."""
    s = session()
    s.ask(init())
    first = hammer(s, 10, 3)
    old_partner = steps(first, "swap")[0][3]
    out = hammer(s, 10, 3)
    kinds = [line[0] for line in out if line[0] != "act"]
    assert kinds == ["remove", "swap", "swap", "insert", "insert"]
    here = hot_place_after = old_partner
    swaps = steps(out, "swap")
    assert {swaps[0][2], swaps[1][2]} == {"10", here}
    assert s.ask("counts")[0][1:] == ["3", "0", "1"]
    assert hot_place_after


@pytest.mark.integration
def test_a_row_swapped_in_an_earlier_epoch_is_undone_then_the_hot_row_moves(
    session: Callable[[], Session],
) -> None:
    """After an epoch: undo the pair, then move the hot row's home."""
    s = session()
    s.ask(init())
    old_partner = steps(hammer(s, 10, 3), "swap")[0][3]
    s.ask("epoch")
    out = hammer(s, 10, 3)
    kinds = [line[0] for line in out if line[0] != "act"]
    assert kinds == ["swap", "remove", "swap", "insert"]
    undo, move = steps(out, "swap")
    assert undo[4] == "1" and {undo[2], undo[3]} == {"10", old_partner}
    assert move[4] == "0" and move[2] == "10"
    assert s.ask("counts")[0][1:] == ["2", "1", "0"]


@pytest.mark.integration
def test_the_tracker_counts_the_row_the_program_addressed(
    session: Callable[[], Session],
) -> None:
    """A row keeps its count when swapped; the row left behind starts at 1."""
    s = session()
    s.ask(init())
    hammer(s, 10, 3)
    moved_to = s.ask("partner 0 10")[0][1]
    assert s.ask("act 0 10")[0][1] == "1"
    assert s.ask(f"act 0 {moved_to}")[0][1] == "4"


@pytest.mark.integration
def test_a_partner_is_a_row_nothing_tracks_or_holds(
    session: Callable[[], Session],
) -> None:
    """In a 12-row bank, over 64 draws, partners avoid excluded rows."""
    s = session()
    s.ask(init(rows=12, banks=64, hrt=100, rit=100))
    for bank in range(64):
        for r in range(1, 5):
            s.ask(f"act {bank} {r}")
        out = s.ask(f"act {bank} 0") + s.ask(f"act {bank} 0")
        out += s.ask(f"act {bank} 0")
        partner = int(steps(out, "swap")[0][3])
        assert partner not in {0, 1, 2, 3, 4}
        # Row 5 triggers next; its partner must also avoid the pair just made.
        out = s.ask(f"act {bank} 5") + s.ask(f"act {bank} 5")
        out += s.ask(f"act {bank} 5")
        second = int(steps(out, "swap")[0][3])
        assert second not in {0, 1, 2, 3, 4, 5, partner}


@pytest.mark.integration
def test_a_full_table_first_undoes_an_unlocked_pair_the_tracker_does_not_hold(
    session: Callable[[], Session],
) -> None:
    """With the table full of last epoch's pairs, a new swap evicts one."""
    s = session()
    s.ask(init(rit=4, rows=500))
    hammer(s, 10, 3)
    hammer(s, 20, 3)
    assert s.ask("size 0")[0][1] == "4"
    s.ask("epoch")
    out = hammer(s, 30, 3)
    first = [line[0] for line in out if line[0] != "act"]
    assert first[:2] == ["swap", "remove"]
    assert steps(out, "swap")[0][4] == "1"
    assert int(s.ask("size 0")[0][1]) <= 4


@pytest.mark.regression
@pytest.mark.integration
def test_a_table_larger_than_the_bank_still_evicts_before_rows_run_out(
    session: Callable[[], Session],
) -> None:
    """A table sized beyond the row count evicts old pairs instead of failing.

    A long hammer on a bank whose table is bigger than its rows (the sizing at
    a low threshold) ended with "no row left to swap with", because the table
    only evicted when it reached its own size, which is never.
    """
    s = session()
    s.ask(init(rows=20, rit=100, hrt=100, banks=1))
    out: List[List[str]] = []
    for _epoch in range(6):
        out += hammer(s, 1, 12)
        s.ask("epoch")
    assert not any(line[0] == "error" for line in out)
    assert int(s.ask("size 0")[0][1]) <= 16


@pytest.mark.integration
def test_a_full_table_of_locked_pairs_cannot_take_a_swap(
    session: Callable[[], Session],
) -> None:
    """Nothing is evictable inside the epoch, which is a configuration error."""
    s = session()
    s.ask(init(rit=4, rows=500))
    hammer(s, 10, 3)
    hammer(s, 20, 3)
    out = hammer(s, 30, 3)
    assert any(line[0] == "error" for line in out)


@pytest.mark.integration
def test_the_epoch_clears_the_tracker_and_unlocks_the_table(
    session: Callable[[], Session],
) -> None:
    """After an epoch counts restart and pairs are unlocked."""
    s = session()
    s.ask(init())
    hammer(s, 10, 3)
    s.ask("epoch")
    assert s.ask("locked 0 10")[0][1] == "0"
    place = hot_place(s, 10)
    assert s.ask(f"act 0 {place}")[0][1] == "1"


@pytest.mark.integration
def test_a_full_tracker_replaces_the_entry_at_the_spillover_count_or_spills(
    session: Callable[[], Session],
) -> None:
    """With 2 entries a third row spills, then replaces an entry."""
    s = session()
    s.ask(init(hrt=2, threshold=100))
    got = [s.ask(f"act 0 {r}")[0][1:3] for r in (1, 2, 3, 3, 3)]
    assert got == [
        ["1", "0"],
        ["1", "0"],
        ["0", "1"],
        ["2", "1"],
        ["3", "1"],
    ]


@pytest.mark.integration
def test_the_table_never_exceeds_its_size(
    session: Callable[[], Session],
) -> None:
    """Many swaps across epochs stay within the table's entries."""
    s = session()
    s.ask(init(rows=5000, hrt=300, rit=30, threshold=2, banks=1))
    biggest = 0
    for i in range(120):
        hammer(s, i, 2)
        if i % 6 == 5:
            s.ask("epoch")
        biggest = max(biggest, int(s.ask("size 0")[0][1]))
    assert biggest <= 30


@pytest.mark.integration
def test_a_re_swaps_two_new_partners_differ(
    session: Callable[[], Session],
) -> None:
    """In a 12-row bank the two draws would collide often if they could."""
    s = session()
    s.ask(init(rows=12, banks=64, hrt=100, rit=100))
    for bank in range(64):
        out = []
        for _ in range(6):
            place = s.ask(f"partner {bank} 0")[0][1]
            place = "0" if place == "-1" else place
            out += s.ask(f"act {bank} {place}")
        swaps = steps(out, "swap")
        assert len(swaps) == 3
        assert swaps[1][3] != swaps[2][3]


@pytest.mark.integration
def test_a_locked_pair_is_not_evicted_even_when_the_tracker_forgot_it(
    session: Callable[[], Session],
) -> None:
    """Pair 10 is locked and untracked once row 20 takes the tracker entry."""
    s = session()
    s.ask(init(rit=4, hrt=1, rows=500))
    hammer(s, 10, 3)
    # Row 20 spills until its count can replace row 10's, then swaps.
    out = []
    for _ in range(6):
        out += s.ask("act 0 20")
    assert len(steps(out, "swap")) == 1
    assert s.ask("size 0")[0][1] == "4"
    out = []
    for _ in range(3):
        place = s.ask("partner 0 20")[0][1]
        out += s.ask(f"act 0 {20 if place == '-1' else place}")
    assert any(line[0] == "error" for line in out)


@pytest.mark.integration
def test_a_pair_the_tracker_holds_is_not_evicted(
    session: Callable[[], Session],
) -> None:
    """After an epoch both pairs are unlocked, but both rows are tracked."""
    s = session()
    s.ask(init(rit=4, rows=500))
    hammer(s, 10, 3)
    hammer(s, 20, 3)
    s.ask("epoch")
    s.ask(f"act 0 {hot_place(s, 10)}")
    s.ask(f"act 0 {hot_place(s, 20)}")
    out = []
    for _ in range(3):
        out += s.ask("act 0 30")
    assert any(line[0] == "error" for line in out)
