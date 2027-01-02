"""Parse and audit the output of one write-continuity checker run."""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field

from utils.failover.targets import STEADY_STATE_GAP_S

INTERVAL_S = 0.2
TIMEOUT_S = 1
_RECORD = re.compile(r"(?:^|\|\s*)(start|ack|fail|present|done)\b(.*)$")


@dataclass
class CheckerRun:
    run_id: str = ""
    started_ms: int | None = None
    acks: dict[int, int] = field(default_factory=dict)
    fails: dict[int, int] = field(default_factory=dict)
    present: set[int] = field(default_factory=set)
    done: bool = False
    woken_ms: int | None = None


def parse_checker_output(text: str) -> CheckerRun:
    run = CheckerRun()
    for line in text.splitlines():
        match = _RECORD.search(line.strip())
        if not match:
            continue
        kind, rest = match.group(1), match.group(2).split()
        try:
            if kind == "start" and len(rest) == 2:
                run.run_id, run.started_ms = rest[0], int(rest[1])
            elif kind in ("ack", "fail") and len(rest) == 2:
                target = run.acks if kind == "ack" else run.fails
                target[int(rest[0])] = int(rest[1])
            elif kind == "present" and len(rest) == 1:
                run.present.add(int(rest[0]))
            elif kind == "done" and not rest:
                run.done = True
        except ValueError:
            continue
    return run


_PROBE = re.compile(r"(?:^|\|\s*)probe(-done|\s+(\S+)\s+(\S.*?))\s*$")


def parse_probe_output(text: str) -> tuple[bool, dict[str, str]]:
    """Return ``(done, records)`` of one probe service's log.

    The probe prints ``probe <key> <value>`` per result and ``probe-done`` last.
    """
    done, records = False, {}
    for line in text.splitlines():
        match = _PROBE.search(line.strip())
        if not match:
            continue
        if match.group(1) == "-done":
            done = True
        else:
            records[match.group(2)] = match.group(3)
    return done, records


def audit(run: CheckerRun) -> list[int]:
    """Return every acknowledged sequence number missing from the engine."""
    return sorted(seq for seq in run.acks if seq not in run.present)


def write_gaps_ms(run: CheckerRun) -> list[tuple[int, int]]:
    """Return ``(start, end)`` of every stretch without an acknowledged write.

    The stretches lie between consecutive acknowledgements, and also from the
    run start to the first one and from the last one to the last attempt.

    Args:
        run: the parsed checker run, with at least one acknowledged write.
    """
    stamps = sorted(run.acks.values())
    started = run.started_ms if run.started_ms is not None else stamps[0]
    ended = max([*run.acks.values(), *run.fails.values()])
    return list(itertools.pairwise([started, *stamps, ended]))


def _outages(run: CheckerRun) -> list[int]:
    """Return the start of every write gap above ``STEADY_STATE_GAP_S``."""
    limit = STEADY_STATE_GAP_S * 1000
    return [start for start, end in write_gaps_ms(run) if end - start > limit]


def _taken_after_waking(run: CheckerRun, at: int) -> bool:
    """Return whether a woken server took this write, with no outage behind it.

    Args:
        run: the parsed checker run.
        at: when the write was acknowledged.
    """
    if run.woken_ms is None or at < run.woken_ms:
        return False
    return all(start < at for start in _outages(run))


def _to_outage_ms(run: CheckerRun, stamps: list[int]) -> int:
    """Return the longest time from a lost write to the outage that follows it.

    Args:
        run: the parsed checker run.
        stamps: when the lost writes were acknowledged, at least one.
    """
    ends = [*_outages(run), write_gaps_ms(run)[-1][1]]
    reach = [min(end for end in ends if end >= at) - at for at in stamps]
    return max(*reach, max(stamps) - min(stamps))


def lost_window_s(run: CheckerRun, lost: list[int]) -> float:
    """Return how many seconds of acknowledged writes the loss reaches back.

    Each lost write counts from its acknowledgement to the start of the next
    outage, a write gap above ``STEADY_STATE_GAP_S``, or to the last attempt
    when no outage follows. The result is the longest of these times, and never
    less than the time from the oldest to the newest lost write. A write that a
    hanging server took after ``woken_ms``, with no outage behind it, counts from
    that moment instead, and the span between oldest and newest leaves it out.

    Args:
        run: the parsed checker run.
        lost: acknowledged sequence numbers missing from the engine.
    """
    if not lost:
        return 0.0
    stamps = [run.acks[seq] for seq in lost]
    woken = [at for at in stamps if _taken_after_waking(run, at)]
    other = [at for at in stamps if at not in woken]
    reach = [at - run.woken_ms for at in woken]
    if other:
        reach.append(_to_outage_ms(run, other))
    return max(reach) / 1000.0


def acks_between(run: CheckerRun, start_ms: int, end_ms: int) -> list[int]:
    """Return the sequence numbers acknowledged in ``[start_ms, end_ms]``."""
    return sorted(seq for seq, at in run.acks.items() if start_ms <= at <= end_ms)


def max_write_gap_s(run: CheckerRun) -> float:
    """Return the longest stretch in seconds without an acknowledged write."""
    if not run.acks:
        return float("inf")
    return max(end - start for start, end in write_gaps_ms(run)) / 1000.0
