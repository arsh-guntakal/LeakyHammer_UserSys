"""Parsing SRS's debug log and replaying it against the paper's algorithm.

With the plugin's "debug" parameter on, SRS prints one line per activation it
counts, per data swap, per change of the row-indirection table, per epoch
reset and per finished swap episode. "check_trace" rebuilds the tracker
(Misra-Gries) and the permutation of the rows from those lines and reports
every way the plugin's own lines disagree with the model. The simulator's
output and the guest's share one stream, so a line is sometimes cut in half; a
missing line shows up as a desync, not a violation.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Set, Tuple, Union

_CONFIG = re.compile(r"\[Ramulator::SRS\] config: (.*)$", re.MULTILINE)
_EVENT = re.compile(
    r"\[Ramulator::SRS\] (?:"
    r"ACT bank=(?P<ab>\d+) row=(?P<arow>\d+) phys=(?P<aphys>\d+)"
    r" count=(?P<acount>\d+)"
    r" spill=(?P<aspill>\d+) clk=(?P<aclk>\d+)"
    r"|SWAP bank=(?P<sb>\d+) a=(?P<sa>\d+) b=(?P<sbb>\d+)"
    r" kind=(?P<skind>\w+) clk=(?P<sclk>\d+)"
    r"|MAP bank=(?P<mb>\d+) logical=(?P<ml>\d+) physical=(?P<mp>-?\d+)"
    r" clk=(?P<mclk>\d+)"
    r"|SWAP-IO bank=(?P<iob>\d+) row=(?P<iorow>\d+) rd=(?P<iord>\d+)"
    r" wr=(?P<iowr>\d+) act=(?P<ioact>\d+)"
    r"|SWAP-END start=(?P<estart>\d+) last=(?P<elast>\d+) cmds=(?P<ecmds>\d+)"
    r"|RESET clk=(?P<resetclk>\d+)"
    r")$",
    re.MULTILINE,
)


@dataclass(frozen=True)
class Event:
    """One logged event.

    - kind (str): "act", "swap", "placeback", "map", "io", "end" or "reset".
    - bank, clk (int): where and when; -1 when not applicable.
    - a, b (int): an activation's row (the one the program addressed) and
      count; a swap's two physical rows; a
      table change's logical and physical row (-1: the entry was removed); an
      episode's first and last swap-command clocks.
    - spill (int): the bank's spillover counter after an activation; for an
      episode end, the number of swap bursts.
    """

    kind: str
    bank: int = -1
    clk: int = -1
    a: int = -1
    b: int = -1
    spill: int = -1
    phys: int = -1


@dataclass
class SrsTrace:
    """What an SRS debug log says.

    - config (dict[str, str]): the plugin's "config:" line.
    - events (list[Event]): in log order.
    """

    config: Dict[str, str]
    events: List[Event] = field(default_factory=list)

    def number(self: "SrsTrace", key: str) -> int:
        """Returns a numeric config value."""
        return int(self.config[key])

    def of_kind(self: "SrsTrace", kind: str) -> List[Event]:
        """Returns the events of one kind, in order."""
        return [e for e in self.events if e.kind == kind]

    def swap_durations_ns(self: "SrsTrace") -> List[Tuple[int, float]]:
        """Returns (swap bursts, ns from decision to last burst) per episode."""
        tck_ns = self.number("tck_ps") / 1000.0
        return [(e.spill, (e.b - e.a) * tck_ns) for e in self.of_kind("end")]


def parse_trace(path: Union[str, Path]) -> SrsTrace:
    """Parses a debug log.

    Raises "ValueError" when the log has no "config:" line.
    """
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    found = _CONFIG.search(text)
    if not found:
        raise ValueError(f"{path}: no SRS config line (is debug on?)")
    config = dict(
        pair.split("=", 1) for pair in found.group(1).split() if "=" in pair
    )
    trace = SrsTrace(config)
    for m in _EVENT.finditer(text):
        if m.group("ab"):
            trace.events.append(
                Event(
                    "act",
                    int(m.group("ab")),
                    int(m.group("aclk")),
                    int(m.group("arow")),
                    int(m.group("acount")),
                    int(m.group("aspill")),
                    int(m.group("aphys")),
                )
            )
        elif m.group("sb"):
            kind = "placeback" if m.group("skind") == "placeback" else "swap"
            trace.events.append(
                Event(
                    kind,
                    int(m.group("sb")),
                    int(m.group("sclk")),
                    int(m.group("sa")),
                    int(m.group("sbb")),
                )
            )
        elif m.group("mb"):
            trace.events.append(
                Event(
                    "map",
                    int(m.group("mb")),
                    int(m.group("mclk")),
                    int(m.group("ml")),
                    int(m.group("mp")),
                )
            )
        elif m.group("iob"):
            trace.events.append(
                Event(
                    "io",
                    int(m.group("iob")),
                    -1,
                    int(m.group("iorow")),
                    int(m.group("iord")),
                    int(m.group("iowr")),
                    int(m.group("ioact")),
                )
            )
        elif m.group("estart"):
            trace.events.append(
                Event(
                    "end",
                    -1,
                    -1,
                    int(m.group("estart")),
                    int(m.group("elast")),
                    int(m.group("ecmds")),
                )
            )
        else:
            trace.events.append(Event("reset", clk=int(m.group("resetclk"))))
    return trace


def parse_counter(path: Union[str, Path], name: str) -> int:
    """Returns a plugin counter printed at the end of a run.

    "name" is the counter's name in the log, such as "srs_num_swaps".

    Raises "ValueError" when the log has no such counter.
    """
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    found = re.search(rf"^\s*{re.escape(name)}: (\d+)", text, re.MULTILINE)
    if not found:
        raise ValueError(f"{path}: no counter '{name}'")
    return int(found.group(1))


@dataclass
class TraceCheck:
    """What replaying a trace found.

    - violations (list[str]): lines the algorithm cannot produce.
    - acts, swaps, placebacks, resets (int): events replayed.
    - desyncs (int): activations whose logged count or spillover differed
      from the model, which is what a lost line looks like.
    - chained (int): swaps of a row that an earlier swap of the epoch had
      already moved, which an RRS would have undone first.
    """

    violations: List[str] = field(default_factory=list)
    acts: int = 0
    swaps: int = 0
    placebacks: int = 0
    resets: int = 0
    desyncs: int = 0
    chained: int = 0


class _Bank:
    """A bank's replayed state: tracker and permutation."""

    def __init__(self: "_Bank") -> None:
        self.hrt: Dict[int, int] = {}
        self.spill = 0
        self.real: Dict[int, int] = {}  # logical -> physical, if displaced
        self.mirror: Dict[int, int] = {}  # physical -> logical, if displaced
        self.locked: Set[int] = set()

    def logical_of(self: "_Bank", physical: int) -> int:
        """Returns the logical row at a physical row."""
        return self.mirror.get(physical, physical)

    def move(self: "_Bank", logical: int, physical: int) -> None:
        """Puts a logical row at a physical row, dropping identity entries."""
        old = self.real.pop(logical, None)
        if old is not None:
            self.mirror.pop(old, None)
        if physical != logical:
            self.real[logical] = physical
            self.mirror[physical] = logical
            self.locked.add(logical)
        else:
            self.locked.discard(logical)


def check_trace(trace: SrsTrace) -> TraceCheck:
    """Replays a trace against the SRS algorithm.

    Checks: the tracker's counts and spillover follow the Misra-Gries rules; a
    mitigation swap starts exactly when a tracked row's count reaches a
    multiple of the threshold, once, and swaps that very row; a place-back
    moves a row that was not touched in this epoch; no swap undoes an earlier
    one; a swap's partner is in range and neither tracked nor displaced; every
    table change equals the permutation the logged data movement makes; the
    table stays within half its entries; the tracker clears and the entries
    unlock at every epoch boundary; place-backs fall on the lazy period.
    """
    result = TraceCheck()
    capacity = trace.number("hrt_entries")
    real_capacity = trace.number("rit_entries") // 2
    threshold = trace.number("threshold")
    rows = trace.number("rows")
    bursts = trace.number("bursts_per_row")
    epoch = trace.number("reset_clk")
    lazy = trace.number("lazy_clk")

    banks: Dict[int, _Bank] = {}
    trigger: Dict[
        int, Tuple[int, int]
    ] = {}  # bank -> (row, clk) awaiting a swap
    moved_in_epoch: Dict[int, Set[int]] = {}
    pending: Dict[Tuple[int, int], Tuple[int, int]] = {}
    swap_events = 0
    swap_bursts = 0
    episode_swaps: List[Tuple[int, int, int]] = []
    episode_io: Dict[Tuple[int, int], Tuple[int, int]] = {}

    def fail(message: str) -> None:
        result.violations.append(message)

    def flush() -> None:
        """Checks the table's last word on each row against the model."""
        for (bank_id, logical), (physical, clk) in pending.items():
            model = banks[bank_id].real.get(logical, logical)
            logged = logical if physical == -1 else physical
            if model != logged:
                fail(
                    f"clk {clk}: table puts row {logical} at {logged}, the "
                    f"swaps put it at {model}"
                )
        pending.clear()

    for e in trace.events:
        if e.kind != "map":
            flush()
        bank = banks.setdefault(e.bank, _Bank())
        if e.kind == "act":
            result.acts += 1
            row, count = e.a, e.b
            if row in bank.hrt:
                bank.hrt[row] += 1
            elif len(bank.hrt) < capacity:
                bank.hrt[row] = 1
            else:
                victim = [r for r, c in bank.hrt.items() if c == bank.spill]
                if victim:
                    del bank.hrt[victim[0]]
                    bank.hrt[row] = bank.spill + 1
                else:
                    bank.spill += 1
            if bank.hrt.get(row, 0) != count or bank.spill != e.spill:
                result.desyncs += 1
                if count:
                    bank.hrt[row] = count
                bank.spill = e.spill
            if count and count % threshold == 0:
                trigger[e.bank] = (e.phys, e.clk)
        elif e.kind == "io":
            episode_io[(e.bank, e.a)] = (e.b, e.spill)
        elif e.kind in ("swap", "placeback"):
            episode_swaps.append((e.bank, e.a, e.b))
            swap_events += 1
            a, b = e.a, e.b
            if not (0 <= a < rows and 0 <= b < rows) or a == b:
                fail(f"clk {e.clk}: swap of rows {a} and {b} of {rows}")
            if e.kind == "swap":
                result.swaps += 1
                due = trigger.pop(e.bank, None)
                if due is None or due != (a, e.clk):
                    fail(
                        f"clk {e.clk}: bank {e.bank} swapped row {a} with no "
                        f"activation of it at a multiple of {threshold}"
                    )
                if b in bank.hrt or b in bank.mirror or b in bank.real:
                    fail(
                        f"clk {e.clk}: row {a} swapped with {b}, which the "
                        f"tracker or the table holds"
                    )
                if bank.logical_of(a) in moved_in_epoch.get(e.bank, set()):
                    result.chained += 1
                moved_in_epoch.setdefault(e.bank, set()).add(bank.logical_of(a))
            else:
                result.placebacks += 1
                if e.clk % lazy and not trigger.get(e.bank):
                    fail(f"clk {e.clk}: place-back off the {lazy}-clock period")
                logical = bank.logical_of(a)
                if logical in bank.locked:
                    fail(
                        f"clk {e.clk}: place-back of row {logical}, which "
                        f"was moved in this epoch"
                    )
            # Apply the data movement to the model.
            la, lb = bank.logical_of(a), bank.logical_of(b)
            for logical in (la, lb):
                old = bank.real.pop(logical, None)
                if old is not None:
                    bank.mirror.pop(old, None)
            bank.move(la, b)
            bank.move(lb, a)
            if len(bank.real) > real_capacity:
                fail(f"clk {e.clk}: table of bank {e.bank} over its capacity")
        elif e.kind == "map":
            pending[(e.bank, e.a)] = (e.b, e.clk)
        elif e.kind == "end":
            moved: Dict[Tuple[int, int], int] = {}
            for bank_id, x, y in episode_swaps:
                for row in (x, y):
                    moved[(bank_id, row)] = moved.get((bank_id, row), 0) + 1
            for key, times in moved.items():
                if episode_io.get(key) != (times * bursts, times * bursts):
                    fail(
                        f"swap traffic of row {key[1]} in bank {key[0]}: "
                        f"{episode_io.get(key)} reads and writes, "
                        f"{times * bursts} of each expected"
                    )
            for key in episode_io:
                if key not in moved:
                    fail(f"swap traffic of row {key[1]}, which no swap moved")
            episode_swaps.clear()
            episode_io.clear()
            swap_bursts += e.spill
        else:
            result.resets += 1
            if e.clk % epoch:
                fail(f"reset at clk {e.clk}, not a multiple of {epoch}")
            for state in banks.values():
                state.hrt.clear()
                state.spill = 0
                state.locked.clear()
            moved_in_epoch.clear()
    flush()
    # A normal command can slip between a swap's commands and split its
    # episode, so the bursts are checked over the whole run. The last swaps may
    # not have finished when the run ended.
    needed = 4 * bursts * max(0, swap_events - 2)
    if swap_bursts < needed:
        fail(
            f"{swap_bursts} swap bursts for {swap_events} swaps, fewer than "
            f"the {needed} they need"
        )
    return result


def swap_activations(trace: SrsTrace) -> List[Tuple[int, int]]:
    """Returns the activations of the two rows of each single-swap episode.

    A swap that moves rows X and Y through the controller activates each of
    them for its reads and writes; the count is what a swap adds to a row's
    unmitigated activations (the paper's "latent" activations). Episodes of
    several swaps are left out, because their rows' counts are summed.
    """
    found: List[Tuple[int, int]] = []
    swaps: List[Event] = []
    acts: Dict[Tuple[int, int], int] = {}
    for e in trace.events:
        if e.kind in ("swap", "placeback"):
            swaps.append(e)
        elif e.kind == "io":
            acts[(e.bank, e.a)] = e.phys
        elif e.kind == "end":
            if len(swaps) == 1:
                x = acts.get((swaps[0].bank, swaps[0].a), 0)
                y = acts.get((swaps[0].bank, swaps[0].b), 0)
                found.append((x, y))
            swaps.clear()
            acts.clear()
    return found
