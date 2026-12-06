"""Parsing DREAM-C's debug log and checking it against the specified algorithm.

With the plugin's "debug" parameter on, DREAM-C prints one line per counted
activation, per table-entry reset and per mitigation round. "check_trace"
replays those lines and reports every way they disagree with the algorithm of
the DREAM paper (shared counter table, threshold, restart at 1, gradual reset,
rate limit). The simulator's output and the guest's share one stream, so a line
is sometimes cut in half; the checks accept a missing line (counts are lower
bounds) and flag only what the lines that survived contradict.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Tuple, Union

_CONFIG = re.compile(r"\[Ramulator::DREAM\] config: (.*)$", re.MULTILINE)
_MASKS = re.compile(
    r"\[Ramulator::DREAM\]   rank=(\d+):((?: \d+)+)$", re.MULTILINE
)
_EVENT = re.compile(
    r"\[Ramulator::DREAM\] (?:"
    r"(?P<act>ACT) rank=(?P<ar>\d+) bank=(?P<ab>\d+) row=(?P<arow>\d+)"
    r" idx=(?P<aidx>\d+) count=(?P<acount>\d+) clk=(?P<aclk>\d+)"
    r"|(?P<reset>RESET) rank=(?P<rr>\d+) idx=(?P<ridx>\d+) clk=(?P<rclk>\d+)"
    r"|(?P<kind>T_TH hit|RMAQ skip): rank=(?P<hr>\d+) bank_in_rank=(?P<hb>\d+)"
    r" row=(?P<hrow>\d+) dct_idx=(?P<hidx>\d+) clk=(?P<hclk>\d+)"
    r"(?: -> issuing (?P<drfm>\d+) DRFMab)?"
    r")$",
    re.MULTILINE,
)


@dataclass(frozen=True)
class Event:
    """One logged event.

    - kind (str): "act", "reset", "hit" (a mitigation round) or "skip" (a
      round suppressed by the rate limit).
    - rank, index, clk (int): where and when. "index" is the DCT entry.
    - bank, row (int): the activated row; -1 for a reset.
    - count (int): the entry's value before an activation; -1 otherwise.
    - drfm (int): the DRFMab commands a hit issued; 0 otherwise.
    """

    kind: str
    rank: int
    index: int
    clk: int
    bank: int = -1
    row: int = -1
    count: int = -1
    drfm: int = 0


@dataclass
class DreamTrace:
    """What a DREAM-C debug log says.

    - config (dict[str, str]): the plugin's "config:" line, as key/value text.
    - masks (dict[int, list[int]]): the first XOR mask of every bank, per rank.
    - events (list[Event]): activations, resets, hits and skips in log order.
    """

    config: Dict[str, str]
    masks: Dict[int, List[int]]
    events: List[Event] = field(default_factory=list)

    def of_kind(self: "DreamTrace", kind: str) -> List[Event]:
        """Returns the events of one kind, in order."""
        return [e for e in self.events if e.kind == kind]

    def number(self: "DreamTrace", key: str) -> int:
        """Returns a numeric config value."""
        return int(self.config[key])


def parse_trace(path: Union[str, Path]) -> DreamTrace:
    """Parses a debug log written by a run with the plugin's debug on.

    Raises "ValueError" when the log has no "config:" line.
    """
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    found = _CONFIG.search(text)
    if not found:
        raise ValueError(f"{path}: no DREAM config line (is debug on?)")
    config = dict(
        pair.split("=", 1) for pair in found.group(1).split() if "=" in pair
    )
    masks = {
        int(m.group(1)): [int(v) for v in m.group(2).split()]
        for m in _MASKS.finditer(text)
    }
    trace = DreamTrace(config, masks)
    for m in _EVENT.finditer(text):
        if m.group("act"):
            trace.events.append(
                Event(
                    "act",
                    int(m.group("ar")),
                    int(m.group("aidx")),
                    int(m.group("aclk")),
                    int(m.group("ab")),
                    int(m.group("arow")),
                    int(m.group("acount")),
                )
            )
        elif m.group("reset"):
            trace.events.append(
                Event(
                    "reset",
                    int(m.group("rr")),
                    int(m.group("ridx")),
                    int(m.group("rclk")),
                )
            )
        else:
            trace.events.append(
                Event(
                    "hit" if m.group("kind") == "T_TH hit" else "skip",
                    int(m.group("hr")),
                    int(m.group("hidx")),
                    int(m.group("hclk")),
                    int(m.group("hb")),
                    int(m.group("hrow")),
                    drfm=int(m.group("drfm") or 0),
                )
            )
    return trace


def parse_counter(path: Union[str, Path], name: str) -> int:
    """Returns a plugin counter printed at the end of a run.

    "name" is the counter's name in the log, such as "dream_num_acts".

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
    - acts, hits, skips, resets (int): events that passed through the checks.
    - desyncs (int): activations whose logged count differed from the replayed
      one, which is what a lost line looks like; not a violation by itself.
    - unmatched_at_threshold (int): activations seen at the threshold with no
      hit or skip line at the same clock, again a lost-line symptom.
    """

    violations: List[str] = field(default_factory=list)
    acts: int = 0
    hits: int = 0
    skips: int = 0
    resets: int = 0
    desyncs: int = 0
    unmatched_at_threshold: int = 0


def check_trace(trace: DreamTrace) -> TraceCheck:
    """Replays a trace against the DREAM-C algorithm.

    Checks: the DCT entry of every activation follows the grouping function
    (for one segment per bank, with the printed masks); counts never exceed the
    threshold; every round starts from a counter at the threshold and restarts
    it at 1; the vertical-sharing factor is the number of DRFMab commands per
    round; entries are reset in order, one per rank every fixed interval; a
    group is not mitigated twice within the rate limit's window.
    """
    result = TraceCheck()
    threshold = trace.number("threshold")
    entries = trace.number("dct_entries_per_subch")
    sharing = trace.number("vertical_sharing")
    reset_clk = trace.number("clk_per_entry_reset")
    age = trace.number("rmaq_age_clk")
    rmaq = trace.number("rmaq_entries")
    random = trace.config["grouping"] == "random"

    # Replayed counter per (rank, index); None until a first line is seen.
    state: Dict[Tuple[int, int], int] = {}
    last_reset: Dict[int, Event] = {}
    hits_by_rank: Dict[int, List[Event]] = {}
    pending: Dict[Tuple[int, int, int], int] = {}

    for e in trace.events:
        if e.kind == "act":
            result.acts += 1
            if sharing == 1 and trace.masks.get(e.rank):
                want = e.row % entries
                if random:
                    want ^= trace.masks[e.rank][e.bank]
                if e.index != want:
                    result.violations.append(
                        f"clk {e.clk}: row {e.row} of bank {e.bank} counted in "
                        f"entry {e.index}, the grouping function gives {want}"
                    )
            if e.count > threshold:
                result.violations.append(
                    f"clk {e.clk}: entry {e.index} counted {e.count} "
                    f"above the threshold {threshold}"
                )
            key = (e.rank, e.index)
            if key in state and state[key] != e.count:
                result.desyncs += 1
            if e.count >= threshold:
                pending[(e.rank, e.bank, e.clk)] = e.count
            state[key] = e.count + 1 if e.count < threshold else -1
        elif e.kind == "reset":
            result.resets += 1
            state[(e.rank, e.index)] = 0
            prev = last_reset.get(e.rank)
            if prev is None:
                if e.clk != reset_clk:
                    result.violations.append(
                        f"rank {e.rank}: first reset at clk {e.clk}, "
                        f"not {reset_clk}"
                    )
            else:
                steps, rest = divmod(e.clk - prev.clk, reset_clk)
                if rest or (e.index - prev.index) % entries != steps % entries:
                    result.violations.append(
                        f"rank {e.rank}: reset of entry {e.index} at clk "
                        f"{e.clk} after entry {prev.index} at {prev.clk} "
                        f"does not follow the {reset_clk}-clock cadence"
                    )
            last_reset[e.rank] = e
        else:
            if e.kind == "hit":
                result.hits += 1
                if e.drfm != sharing:
                    result.violations.append(
                        f"clk {e.clk}: round issued {e.drfm} DRFMab, "
                        f"vertical sharing is {sharing}"
                    )
            else:
                result.skips += 1
            pending.pop((e.rank, e.bank, e.clk), None)
            state[(e.rank, e.index)] = 1
            recent = [
                h
                for h in hits_by_rank.get(e.rank, [])
                if h.index == e.index and e.clk - h.clk < age
            ]
            others = {
                h.index
                for h in hits_by_rank.get(e.rank, [])
                if e.clk - h.clk < age and h.index != e.index
            }
            if rmaq > 0 and e.kind == "hit" and recent and len(others) < rmaq:
                result.violations.append(
                    f"clk {e.clk}: entry {e.index} mitigated again "
                    f"{e.clk - recent[-1].clk} clocks after a round "
                    f"(rate limit {age})"
                )
            if rmaq > 0 and e.kind == "skip" and not recent:
                result.violations.append(
                    f"clk {e.clk}: round for entry {e.index} skipped though "
                    f"no round for it ran in the last {age} clocks"
                )
            if e.kind == "hit":
                hits_by_rank.setdefault(e.rank, []).append(e)
    result.unmatched_at_threshold = len(pending)
    return result
