"""DREAM-R's sampling and delayed-mitigation logic against the paper."""

import random
import subprocess
from pathlib import Path
from typing import Callable, List

import pytest

from leakyhammer import paths

HARNESS = Path(__file__).parent / "harness" / "dream_r_core.cc"
PLUGIN_SRC = paths.PLUGIN_SRC_DIR

Driver = Callable[[List[str]], List[List[str]]]

GROUP_SIZE = 8
"""Banks a DRFMsb covers: the same bank index in each of 8 bank groups."""


@pytest.fixture(scope="module")
def harness_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Compiles the core harness once."""
    out = tmp_path_factory.mktemp("dream_r") / "harness"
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
    tracker: str = "para",
    p_inv: int = 1,
    window: int = 4,
    atm: int = 20,
    rmaq: int = 0,
    age: int = 1000,
    seed: int = 7,
) -> str:
    """Returns the harness line that builds a core (1 rank, 8 x 4 banks)."""
    return f"init 1 8 4 {tracker} {p_inv} {window} {atm} {rmaq} {age} {seed}"


def bank(group_index: int, bank_group: int) -> int:
    """Returns a bank's index in its rank (4 banks per group)."""
    return bank_group * 4 + group_index


@pytest.mark.integration
def test_the_second_sample_in_a_group_is_what_triggers_the_drfm(
    drive: Driver,
) -> None:
    """PARA that always samples: an empty DAR needs no DRFM, a full one does."""
    out = drive([init(), "act 0 0 10 1", "act 0 0 11 2", "dar 0 0"])
    assert out[0] == ["act", "1", "0", "0"]
    assert out[1] == ["act", "1", "0", "0"]
    assert out[2] == ["drfm", "0", "0", "1", "sample"]
    assert out[3] == ["dar", "1", "11", "0"]


@pytest.mark.integration
def test_a_drfm_mitigates_the_valid_dars_of_all_eight_banks_of_its_group(
    drive: Driver,
) -> None:
    """Banks with one index in every bank group share a DRFM; others stay."""
    script = [init()]
    # Banks of group 2 in bank groups 0..4 hold a row; bank 0 of group 0 too.
    script += [f"act 0 {bank(2, g)} {100 + g} {g}" for g in range(5)]
    script += ["act 0 1 50 10", "act 0 5 51 11"]
    # A second sample in bank (group 2, bank group 0) triggers the DRFM.
    script += [f"act 0 {bank(2, 0)} 77 20"]
    script += [f"dar 0 {bank(2, g)}" for g in range(8)] + ["dar 0 1", "dar 0 5"]
    out = drive(script)
    drfm = [line for line in out if line[0] == "drfm"]
    # bank 1 and 5 (index 1) are a different group; the 5 valid DARs of group 2
    # were mitigated together.
    assert drfm == [["drfm", "0", "2", "5", "sample"]]
    dars = [line for line in out if line[0] == "dar"]
    assert [d[1] for d in dars[:8]] == ["1", "0", "0", "0", "0", "0", "0", "0"]
    assert [d[2] for d in dars[:1]] == ["77"]
    assert [d[1] for d in dars[8:]] == ["1", "1"]


@pytest.mark.integration
def test_atm_alone_forces_the_drfm_at_the_21st_activation(
    drive: Driver,
) -> None:
    """With a tiny probability, the sampled row is mitigated after 21 ACTs."""
    # Find a seed whose first activation samples and whose next 40 do not.
    for seed in range(2000):
        script = [init(p_inv=50, atm=20, seed=seed)]
        script += [f"act 0 0 9 {i}" for i in range(60)]
        out = drive(script)
        acts = [line for line in out if line[0] == "act"]
        if acts[0][1] == "1" and all(a[1] == "0" for a in acts[1:40]):
            break
    else:
        pytest.fail("no seed samples only the first activation")
    first = next(i for i, line in enumerate(out) if line[0] == "drfm")
    activation = sum(1 for line in out[:first] if line[0] == "act")
    assert out[first][4] == "atm"
    # The sampled activation is #1; its row's 21st later activation is #22.
    assert activation == 22


@pytest.mark.integration
def test_para_samples_one_activation_in_p_inv_on_average(drive: Driver) -> None:
    """The fraction of sampled activations is 1/p_inv."""
    n = 40000
    script = [init(p_inv=50, atm=10**6, seed=3)]
    script += [f"act 0 {i % 32} {i} {i}" for i in range(n)]
    out = drive(script)
    sampled = sum(1 for line in out if line[0] == "act" and line[1] == "1")
    assert sampled == pytest.approx(n / 50, rel=0.1)


@pytest.mark.integration
def test_mint_selects_exactly_one_activation_in_every_window(
    drive: Driver,
) -> None:
    """Each window of W activations of a bank selects exactly one."""
    w, windows = 10, 40
    script = [init("mint", window=w, atm=10**6, seed=5)]
    script += [f"act 0 0 {i} {i}" for i in range(w * windows)]
    out = drive(script)
    picked = [
        1 if (line[1] == "1" or line[2] == "1") else 0
        for line in out
        if line[0] == "act"
    ]
    for k in range(windows):
        assert sum(picked[k * w : (k + 1) * w]) == 1


@pytest.mark.integration
def test_mint_holds_the_second_selection_in_the_mc_sar_until_the_window_ends(
    drive: Driver,
) -> None:
    """A full DAR makes a row wait in MC-SAR; the DRFMsb comes at window end."""
    w = 6
    script = [init("mint", window=w, atm=10**6, seed=2)]
    script += [f"act 0 0 {i} {i}" for i in range(w * 6)]
    out = drive(script)
    kinds = [line for line in out if line[0] in ("act", "drfm", "explicit")]
    acts = [line for line in kinds if line[0] == "act"]
    mcsar = [i for i, a in enumerate(acts) if a[2] == "1"]
    drfm_at = []
    count = -1
    for line in kinds:
        if line[0] == "act":
            count += 1
        elif line[0] == "drfm":
            drfm_at.append(count)
    assert mcsar, "no selection landed in MC-SAR"
    assert all(line[4] == "window" for line in kinds if line[0] == "drfm")
    # Each DRFM is at the first activation of a window, one window after the
    # selection that waited in MC-SAR.
    assert all(a % w == 0 for a in drfm_at)
    assert len(drfm_at) == len(mcsar) or len(drfm_at) == len(mcsar) - 1


@pytest.mark.integration
def test_mint_explicit_sampling_fills_the_dars_of_banks_holding_a_selection(
    drive: Driver,
) -> None:
    """At a window end the group's held rows enter their DARs after the DRFM."""
    w = 4
    script = [init("mint", window=w, atm=10**6, seed=9)]
    # Two banks of one group (bank group 0 and 1, index 0) run the same windows.
    for i in range(w * 12):
        script += [
            f"act 0 {bank(0, 0)} {i} {2 * i}",
            f"act 0 {bank(0, 1)} {i} {2 * i + 1}",
        ]
    out = drive(script)
    explicit = [line for line in out if line[0] == "explicit"]
    assert explicit, "no explicit sampling happened"
    assert {int(e[1]) for e in explicit} <= {bank(0, g) for g in range(8)}


@pytest.mark.integration
def test_the_rate_limit_skips_a_row_sampled_within_two_trefi(
    drive: Driver,
) -> None:
    """MINT with a queue does not select a row again within its age."""
    w = 2
    script = [init("mint", window=w, atm=10**6, rmaq=3, age=10**9, seed=1)]
    script += [f"act 0 0 5 {i}" for i in range(200)]
    out = drive(script)
    skipped = sum(1 for line in out if line[0] == "act" and line[3] == "1")
    sampled = sum(1 for line in out if line[0] == "act" and line[1] == "1")
    assert sampled == 1
    assert skipped > 10


@pytest.mark.integration
def test_the_rate_limit_forgets_a_row_after_two_trefi(drive: Driver) -> None:
    """With entries expiring, far fewer selections are skipped than without.

    Some remain: a row explicitly sampled at a window's first activation is in
    the queue when that same activation is selected.
    """

    def skips(age: int) -> int:
        script = [init("mint", window=2, atm=10**6, rmaq=3, age=age, seed=1)]
        script += [f"act 0 0 5 {i * 1000}" for i in range(200)]
        out = drive(script)
        return sum(1 for line in out if line[0] == "act" and line[3] == "1")

    assert skips(10**9) > 90
    assert skips(100) < 0.4 * skips(10**9)


@pytest.mark.integration
def test_without_a_queue_the_same_row_is_sampled_in_every_window(
    drive: Driver,
) -> None:
    """The control for the rate limit: no queue, no skips."""
    w = 2
    script = [init("mint", window=w, atm=10**6, rmaq=0, seed=1)]
    script += [f"act 0 0 5 {i}" for i in range(200)]
    out = drive(script)
    assert sum(1 for line in out if line[0] == "act" and line[3] == "1") == 0
    assert (
        sum(
            1
            for line in out
            if line[0] == "act" and (line[1] == "1" or line[2] == "1")
        )
        == 100
    )


def _rlp(drive: Driver, tracker: str, banks_active: int) -> float:
    """Mean valid DARs per DRFMsb for uniform activations of one group."""
    rng = random.Random(11)
    n = 200000
    script = [init(tracker, p_inv=99, window=99, atm=20, seed=4)]
    members = [bank(1, g) for g in range(banks_active)]
    script += [
        f"act 0 {rng.choice(members)} {rng.randrange(65536)} {i}"
        for i in range(n)
    ]
    out = drive(script)
    valid = [int(line[3]) for line in out if line[0] == "drfm"]
    return sum(valid) / len(valid)


@pytest.mark.integration
def test_delaying_the_drfm_raises_the_mitigation_parallelism_of_mint(
    drive: Driver,
) -> None:
    """With 8 banks active MINT mitigates about 7.5 rows per DRFMsb."""
    assert _rlp(drive, "mint", 8) == pytest.approx(7.5, abs=0.6)


@pytest.mark.integration
def test_para_mitigates_several_rows_per_drfm_but_fewer_than_mint(
    drive: Driver,
) -> None:
    """PARA's delayed DRFM covers about 3 DARs, fewer than MINT's."""
    para = _rlp(drive, "para", 8)
    assert 2.0 <= para <= 4.5
    assert para < _rlp(drive, "mint", 8)
