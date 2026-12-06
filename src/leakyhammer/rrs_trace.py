"""Parsing RRS's debug log and replaying it against a reference model.

With the plugin's "debug" parameter on, RRS prints one line per activation it
counts, per swap it issues, per row-indirection-table change and per epoch
reset. "check_trace" rebuilds the hot-row tracker (Misra-Gries) and the table
from those lines and reports every way the plugin's own lines disagree with
the model. The simulator's output and the guest's share one stream, so a line
is sometimes cut in half; a missing line shows up as a desync, not a violation.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Tuple, Union

_CONFIG = re.compile(r"\[Ramulator::RRS\] config: (.*)$", re.MULTILINE)
_EVENT = re.compile(
    r"\[Ramulator::RRS\] (?:"
    r"ACT bank=(?P<ab>\d+) row=(?P<arow>\d+) phys=(?P<aphys>\d+)"
    r" count=(?P<acount>\d+)"
    r" spill=(?P<aspill>\d+) clk=(?P<aclk>\d+)"
    r"|SWAP bank=(?P<sb>\d+) src=(?P<ssrc>\d+) dst=(?P<sdst>\d+)"
    r" clk=(?P<sclk>\d+)"
    r"|(?P<rkind>RIT-INSERT|RIT-REMOVE) bank=(?P<rb>\d+) a=(?P<ra>\d+)"
    r" b=(?P<rbb>\d+) clk=(?P<rclk>\d+)"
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

    - kind (str): "act", "swap", "insert", "remove", "io", "end" or "reset".
    - bank, clk (int): where and when; -1 when not applicable.
    - a, b (int): rows. An activation's row (the one the program addressed)
      and count, a swap's source and
      destination, a table change's two rows, an episode's first and last
      swap command clocks.
    - spill (int): the bank's spillover counter after an activation; for an
      episode end, the number of swap column commands (RD and WR) it moved; for
      "io", the writes of a row in the episode (a is the row, b its reads and
      phys its activations).
    """

    kind: str
    bank: int = -1
    clk: int = -1
    a: int = -1
    b: int = -1
    spill: int = -1
    phys: int = -1


@dataclass
class RrsTrace:
    """What an RRS debug log says.

    - config (dict[str, str]): the plugin's "config:" line.
    - events (list[Event]): in log order.
    """

    config: Dict[str, str]
    events: List[Event] = field(default_factory=list)

    def number(self: "RrsTrace", key: str) -> int:
        """Returns a numeric config value."""
        return int(self.config[key])

    def of_kind(self: "RrsTrace", kind: str) -> List[Event]:
        """Returns the events of one kind, in order."""
        return [e for e in self.events if e.kind == kind]

    def swap_durations_ns(self: "RrsTrace") -> List[Tuple[int, float]]:
        """Returns (column commands, ns from decision to last) per episode."""
        tck_ns = self.number("tck_ps") / 1000.0
        return [(e.spill, (e.b - e.a) * tck_ns) for e in self.of_kind("end")]


def parse_trace(path: Union[str, Path]) -> RrsTrace:
    """Parses a debug log.

    Raises "ValueError" when the log has no "config:" line.
    """
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    found = _CONFIG.search(text)
    if not found:
        raise ValueError(f"{path}: no RRS config line (is debug on?)")
    config = dict(
        pair.split("=", 1) for pair in found.group(1).split() if "=" in pair
    )
    trace = RrsTrace(config)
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
            trace.events.append(
                Event(
                    "swap",
                    int(m.group("sb")),
                    int(m.group("sclk")),
                    int(m.group("ssrc")),
                    int(m.group("sdst")),
                )
            )
        elif m.group("rkind"):
            trace.events.append(
                Event(
                    "insert" if m.group("rkind") == "RIT-INSERT" else "remove",
                    int(m.group("rb")),
                    int(m.group("rclk")),
                    int(m.group("ra")),
                    int(m.group("rbb")),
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


@dataclass
class TraceCheck:
    """What replaying a trace found.

    - violations (list[str]): lines the algorithm cannot produce.
    - acts, swaps, unswaps, resets (int): events replayed; "unswaps" are
      swaps of a pair the table already holds.
    - desyncs (int): activations whose logged count or spillover differed from
      the model, which is what a lost line looks like.
    """

    violations: List[str] = field(default_factory=list)
    acts: int = 0
    swaps: int = 0
    unswaps: int = 0
    resets: int = 0
    desyncs: int = 0


def check_trace(trace: RrsTrace) -> TraceCheck:
    """Replays a trace against the Randomized Row-Swap algorithm.

    Checks: the tracker's counts and spillover follow the Misra-Gries rules; a
    swap starts exactly when a tracked row's count reaches a multiple of the
    threshold; a new swap's destination is a row of the bank that the tracker
    and the table do not hold; every table change matches a swap just issued
    (or removes a pair the table holds); the table never exceeds its capacity;
    after the pair of a hot row is undone it is the hot row's home that is
    swapped on; the tracker clears at every epoch boundary; the swaps move at
    least the bursts of four row transfers each.
    """
    result = TraceCheck()
    capacity = trace.number("hrt_entries")
    rit_capacity = trace.number("rit_entries")
    threshold = trace.number("threshold")
    rows = trace.number("rows")
    bursts = trace.number("bursts_per_row")
    epoch = trace.number("reset_clk")

    hrt: Dict[int, Dict[int, int]] = {}
    spill: Dict[int, int] = {}
    rit: Dict[int, Dict[int, int]] = {}
    swaps_at: Dict[Tuple[int, int], List[Event]] = {}
    trigger_row: Dict[Tuple[int, int], int] = {}
    undone: Dict[Tuple[int, int], Tuple[int, int]] = {}
    swap_commands = 0
    swap_events = 0
    episode_swaps: List[Tuple[int, int, int]] = []
    episode_io: Dict[Tuple[int, int], Tuple[int, int]] = {}

    def fail(message: str) -> None:
        result.violations.append(message)

    for e in trace.events:
        table = hrt.setdefault(e.bank, {})
        pairs = rit.setdefault(e.bank, {})
        if e.kind == "act":
            result.acts += 1
            row, count = e.a, e.b
            program_row = pairs.get(e.phys, e.phys)
            if row != program_row:
                fail(
                    f"clk {e.clk}: tracker counted row {row}; the table says "
                    f"physical row {e.phys} serves row {program_row}"
                )
            if row in table:
                table[row] += 1
            elif len(table) < capacity:
                table[row] = 1
            else:
                victim = [
                    r for r, c in table.items() if c == spill.get(e.bank, 0)
                ]
                if victim:
                    del table[victim[0]]
                    table[row] = spill.get(e.bank, 0) + 1
                else:
                    spill[e.bank] = spill.get(e.bank, 0) + 1
            model = table.get(row, 0)
            if model != count or spill.get(e.bank, 0) != e.spill:
                result.desyncs += 1
                # Follow the plugin so one lost line costs one comparison.
                if count:
                    table[row] = count
                spill[e.bank] = e.spill
            if count and count % threshold == 0:
                swaps_at[(e.bank, e.clk)] = []
                trigger_row[(e.bank, e.clk)] = e.phys
        elif e.kind == "io":
            episode_io[(e.bank, e.a)] = (e.b, e.spill)
        elif e.kind == "swap":
            episode_swaps.append((e.bank, e.a, e.b))
            src, dst = e.a, e.b
            if not (0 <= src < rows and 0 <= dst < rows) or src == dst:
                fail(f"clk {e.clk}: swap of rows {src} and {dst} of {rows}")
            swap_events += 1
            if (e.bank, e.clk) not in swaps_at:
                fail(
                    f"clk {e.clk}: bank {e.bank} swapped rows {src} and {dst} "
                    f"with no row at a multiple of {threshold}"
                )
            else:
                swaps_at[(e.bank, e.clk)].append(e)
            if pairs.get(src) == dst:
                result.unswaps += 1
                undone[(e.bank, e.clk)] = (src, dst)
            else:
                result.swaps += 1
                hot = trigger_row.get((e.bank, e.clk), -1)
                gone = undone.get((e.bank, e.clk))
                if gone and hot in gone and src != (set(gone) - {hot}).pop():
                    fail(
                        f"clk {e.clk}: the pair {gone[0]}<->{gone[1]} of the "
                        f"hot row {hot} was undone but row {src}, not its "
                        f"partner, was swapped"
                    )
                if dst in table or dst in pairs:
                    fail(
                        f"clk {e.clk}: row {src} swapped with {dst}, which the "
                        f"tracker or the table holds"
                    )
        elif e.kind == "insert":
            held = swaps_at.get((e.bank, e.clk), [])
            if not any({s.a, s.b} == {e.a, e.b} for s in held):
                fail(
                    f"clk {e.clk}: table pair {e.a}<->{e.b} matches no swap "
                    f"issued at that clock"
                )
            pairs[e.a], pairs[e.b] = e.b, e.a
            if len(pairs) > rit_capacity:
                fail(f"clk {e.clk}: table of bank {e.bank} over its capacity")
        elif e.kind == "remove":
            if pairs.get(e.a) != e.b or pairs.get(e.b) != e.a:
                fail(
                    f"clk {e.clk}: removed pair {e.a}<->{e.b} is not in the "
                    f"table of bank {e.bank}"
                )
            pairs.pop(e.a, None)
            pairs.pop(e.b, None)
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
            swap_commands += e.spill
        else:
            result.resets += 1
            if e.clk % epoch:
                fail(f"reset at clk {e.clk}, not a multiple of {epoch}")
            hrt.clear()
            spill.clear()
    # A normal command can slip between a swap's commands and split its
    # episode, so the bursts are checked over the whole run. The last swaps may
    # not have finished when the run ended.
    needed = 4 * bursts * max(0, swap_events - 2)
    if swap_commands < needed:
        fail(
            f"{swap_commands} swap bursts for {swap_events} swaps, fewer "
            f"than the {needed} bursts they need"
        )
    return result


def parse_counter(path: Union[str, Path], name: str) -> int:
    """Returns a plugin counter printed at the end of a run.

    "name" is the counter's name in the log, such as "rss_num_swaps".

    Raises "ValueError" when the log has no such counter.
    """
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    found = re.search(rf"^\s*{re.escape(name)}: (\d+)", text, re.MULTILINE)
    if not found:
        raise ValueError(f"{path}: no counter '{name}'")
    return int(found.group(1))


def swap_activations(trace: RrsTrace) -> List[Tuple[int, int]]:
    """Returns the activations of the two rows of each single-swap episode.

    A swap that moves rows X and Y through the controller activates each of
    them for its reads and its writes; the count is what a swap adds to a row's
    unmitigated activations (the paper's "latent" activations). Episodes of
    several swaps are left out, because their rows' counts are summed.
    """
    found: List[Tuple[int, int]] = []
    swaps: List[Event] = []
    acts: Dict[Tuple[int, int], int] = {}
    for e in trace.events:
        if e.kind == "swap":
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
