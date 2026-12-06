"""Parsing DREAM-R's debug log and replaying it against the paper's rules.

With the plugin's "debug" parameter on, DREAM-R prints one line per counted
activation, per sample (into a DAR or the MC-side register), per DRFMsb round
and per skipped sample. "check_trace" rebuilds each bank's DAR, its ATM count,
and (for MINT) its window position and held row from those lines, and reports
what the rules of the paper do not allow. The simulator's output and the
guest's share one stream, so a line is sometimes cut in half; a state that the
surviving lines cannot explain counts as a desync, and the model follows the
log from there.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union

_CONFIG = re.compile(r"\[Ramulator::DREAMR\] config: (.*)$", re.MULTILINE)
_EVENT = re.compile(
    r"\[Ramulator::DREAMR\] (?:"
    r"(?P<act>ACT) rank=(?P<ar>\d+) bank=(?P<ab>\d+) row=(?P<arow>\d+)"
    r" clk=(?P<aclk>\d+)"
    r"|(?P<skip>RMAQ skip) rank=(?P<kr>\d+) bank=(?P<kb>\d+) row=(?P<krow>\d+)"
    r" clk=(?P<kclk>\d+)"
    r"|DRFM rank=(?P<dr>\d+) group=(?P<dg>\d+) reason=(?P<dwhy>\w+)"
    r" valid=(?P<dvalid>\d+) clk=(?P<dclk>\d+)"
    r"|SAMPLE rank=(?P<sr>\d+) bank=(?P<sb>\d+) row=(?P<srow>\d+)"
    r" kind=(?P<skind>\w+) clk=(?P<sclk>\d+)"
    r")$",
    re.MULTILINE,
)


@dataclass(frozen=True)
class Event:
    """One logged event.

    - kind (str): "act", "skip", "drfm" or "sample".
    - rank, clk (int): where and when.
    - bank (int): the bank within the rank; for a DRFM, its group.
    - row (int): the row; -1 for a DRFM.
    - detail (str): a DRFM's reason ("sample", "atm", "window") or a
      sample's kind ("implicit", "mcsar", "explicit").
    - valid (int): the valid DARs a DRFM mitigated.
    """

    kind: str
    rank: int
    bank: int
    clk: int
    row: int = -1
    detail: str = ""
    valid: int = 0


@dataclass
class DreamRTrace:
    """What a DREAM-R debug log says.

    - config (dict[str, str]): the plugin's "config:" line.
    - events (list[Event]): in log order.
    """

    config: Dict[str, str]
    events: List[Event] = field(default_factory=list)

    def number(self: "DreamRTrace", key: str) -> int:
        """Returns a numeric config value."""
        return int(self.config[key])

    def of_kind(self: "DreamRTrace", kind: str) -> List[Event]:
        """Returns the events of one kind, in order."""
        return [e for e in self.events if e.kind == kind]


def parse_trace(path: Union[str, Path]) -> DreamRTrace:
    """Parses a debug log.

    Raises "ValueError" when the log has no "config:" line.
    """
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    found = _CONFIG.search(text)
    if not found:
        raise ValueError(f"{path}: no DREAMR config line (is debug on?)")
    config = dict(
        pair.split("=", 1) for pair in found.group(1).split() if "=" in pair
    )
    trace = DreamRTrace(config)
    for m in _EVENT.finditer(text):
        if m.group("act"):
            trace.events.append(
                Event(
                    "act",
                    int(m.group("ar")),
                    int(m.group("ab")),
                    int(m.group("aclk")),
                    int(m.group("arow")),
                )
            )
        elif m.group("skip"):
            trace.events.append(
                Event(
                    "skip",
                    int(m.group("kr")),
                    int(m.group("kb")),
                    int(m.group("kclk")),
                    int(m.group("krow")),
                )
            )
        elif m.group("dwhy"):
            trace.events.append(
                Event(
                    "drfm",
                    int(m.group("dr")),
                    int(m.group("dg")),
                    int(m.group("dclk")),
                    detail=m.group("dwhy"),
                    valid=int(m.group("dvalid")),
                )
            )
        else:
            trace.events.append(
                Event(
                    "sample",
                    int(m.group("sr")),
                    int(m.group("sb")),
                    int(m.group("sclk")),
                    int(m.group("srow")),
                    detail=m.group("skind"),
                )
            )
    return trace


def parse_counter(path: Union[str, Path], name: str) -> int:
    """Returns a plugin counter printed at the end of a run.

    "name" is the counter's name in the log, such as "dream_r_num_drfm".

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

    - violations (list[str]): lines the rules cannot produce.
    - acts, rounds, samples, skips (int): events replayed.
    - desyncs (int): states the surviving lines cannot explain.
    - windows (int): complete MINT windows checked (zero for PARA).
    - unexplained_skips (int): skips for a row the replayed queue does not
      hold, which is what a lost sample line looks like.
    - mean_valid (float): mean valid DARs per DRFMsb round (the paper's
      mitigation-level parallelism), 0 when there was no round.
    """

    violations: List[str] = field(default_factory=list)
    acts: int = 0
    rounds: int = 0
    samples: int = 0
    skips: int = 0
    desyncs: int = 0
    windows: int = 0
    unexplained_skips: int = 0
    mean_valid: float = 0.0


@dataclass
class _Bank:
    """A bank's replayed state."""

    dar: Optional[int] = None
    atm: int = 0
    sar: Optional[int] = None
    position: int = 0
    selections: int = 0
    queue: List[Tuple[int, int]] = field(default_factory=list)


def check_trace(trace: DreamRTrace) -> TraceCheck:
    """Replays a trace against DREAM-R's rules.

    Checks: a sample into an occupied DAR is preceded by a DRFMsb (PARA); an
    ATM round comes at the activation that takes the sampled row's count past
    the threshold, and only then; a MINT round comes at a window end with a
    held row, after which the held rows enter their DARs; a MINT bank selects
    exactly one activation per window; a round mitigates all the valid DARs of
    its group and no others and empties them; a round's group is the bank's
    index in its bank group; a skip is for a row sampled within the rate limit's
    window (counted, not flagged, when the sample's line is missing).
    """
    result = TraceCheck()
    tracker = trace.config["tracker"]
    window = trace.number("mint_window")
    atm_threshold = trace.number("atm_threshold")
    banks_per_group = trace.number("banks_per_group")
    bank_groups = trace.number("bank_groups")
    rmaq = trace.number("rmaq_entries")
    age = trace.number("rmaq_age_clk")

    state: Dict[Tuple[int, int], _Bank] = {}
    valid_total = 0

    def bank_of(rank: int, bank: int) -> _Bank:
        return state.setdefault((rank, bank), _Bank())

    def members(rank: int, group: int) -> List[_Bank]:
        return [
            bank_of(rank, g * banks_per_group + group)
            for g in range(bank_groups)
        ]

    def fail(message: str) -> None:
        result.violations.append(message)

    current: Optional[Event] = None
    for e in trace.events:
        if e.kind == "act":
            result.acts += 1
            current = e
            b = bank_of(e.rank, e.bank)
            if b.dar is not None and b.dar == e.row:
                b.atm += 1
                if b.atm > atm_threshold + 1:
                    fail(
                        f"clk {e.clk}: row {e.row} of bank {e.bank} activated "
                        f"{b.atm} times since its sample, ATM threshold is "
                        f"{atm_threshold}"
                    )
            if tracker == "mint":
                if b.position == window:
                    if b.selections != 1:
                        result.desyncs += 1
                    else:
                        result.windows += 1
                    b.position = 0
                    b.selections = 0
                b.position += 1
            continue
        if e.kind == "skip":
            result.skips += 1
            b = bank_of(e.rank, e.bank)
            b.selections += 1
            if not any(
                row == e.row and e.clk - clk < age for row, clk in b.queue
            ):
                # The sample that put the row in the queue may be a lost line.
                result.unexplained_skips += 1
            continue
        if e.kind == "drfm":
            result.rounds += 1
            valid_total += e.valid
            group = e.bank
            if current is None or current.rank != e.rank:
                fail(f"clk {e.clk}: a round with no activation before it")
                continue
            if current.bank % banks_per_group != group:
                fail(
                    f"clk {e.clk}: bank {current.bank} caused a round for "
                    f"group {group}"
                )
            held = members(e.rank, group)
            model_valid = sum(1 for m in held if m.dar is not None)
            if model_valid != e.valid:
                result.desyncs += 1
            if e.detail == "atm":
                b = bank_of(e.rank, current.bank)
                if b.dar != current.row or b.atm != atm_threshold + 1:
                    if b.dar == current.row and b.atm > atm_threshold + 1:
                        fail(
                            f"clk {e.clk}: ATM round after {b.atm} "
                            f"activations, not {atm_threshold + 1}"
                        )
                    elif b.dar != current.row:
                        result.desyncs += 1
                    else:
                        fail(
                            f"clk {e.clk}: ATM round at count {b.atm}, "
                            f"threshold {atm_threshold}"
                        )
            elif e.detail == "window":
                if tracker != "mint":
                    fail(f"clk {e.clk}: a window round under {tracker}")
                else:
                    b = bank_of(e.rank, current.bank)
                    if b.position != 1 or b.sar is None:
                        result.desyncs += 1
            else:
                if tracker != "para":
                    fail(f"clk {e.clk}: a sample round under {tracker}")
                elif bank_of(e.rank, current.bank).dar is None:
                    result.desyncs += 1
            for m in held:
                m.dar = None
                m.atm = 0
            continue
        # A sample.
        result.samples += 1
        b = bank_of(e.rank, e.bank)
        if e.detail == "mcsar":
            if tracker != "mint" or b.dar is None:
                fail(f"clk {e.clk}: row held in MC-SAR with an empty DAR")
            b.sar = e.row
            b.selections += 1
        else:
            if e.detail == "implicit":
                b.selections += 1
                if b.dar is not None:
                    fail(
                        f"clk {e.clk}: sample into the occupied DAR of "
                        f"bank {e.bank}"
                    )
            elif b.sar != e.row:
                result.desyncs += 1
            b.sar = None if e.detail == "explicit" else b.sar
            b.dar = e.row
            b.atm = 0
            if rmaq > 0 and tracker == "mint":
                if len(b.queue) >= rmaq:
                    b.queue.pop(0)
                b.queue.append((e.row, e.clk))
    if result.rounds:
        result.mean_valid = valid_total / result.rounds
    return result
