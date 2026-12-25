"""Why a run waits, and when it probably starts."""

from __future__ import annotations

import heapq
import itertools
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from nx_engine.contracts.compute import RunPriority
from nx_engine.modules.compute.cluster.queues import PROTECTED, VALUES, Share
from nx_engine.modules.compute.cluster.view import Picture, Pod, RunView

MOST_INTERRUPTIONS = 3
"""After this many, a run is protected while it works (proposed)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class People:
    """The names of what a picture only knows by ID."""

    unit: Callable[[str], str]
    """By the name of the queue."""
    run: Callable[[str, str], str | None]
    """The name of the first run, for whoever may see the second one. None when they may not
    know it, because it belongs to another project."""


def in_order(runs: Sequence[RunView]) -> list[RunView]:
    """As Kueue sorts them: the more urgent first, then the older. A run that was interrupted
    keeps the time of its job, so it stands before those that came after it."""
    normal = VALUES[RunPriority.NORMAL.value]
    return sorted(
        runs, key=lambda run: (-VALUES.get(run.priority, normal), run.created_at, run.uid)
    )


def why(run: RunView, picture: Picture, people: People, capacity: int) -> tuple[str, str | None]:
    """The reason in words, and what somebody can do about it."""
    if run.is_wrong:
        return (
            f"The queue does not take this run. It says: {run.is_wrong[:200]}.",
            "Ask the administrator of the cluster.",
        )
    before = f"{_interrupted(run, picture, people)} " if run.interruptions else ""
    if run.has_gpus:
        words, next_step = _starts(run)
    else:
        words, next_step = _waits(run, picture, people, capacity)
    return before + words, next_step


def _interrupted(run: RunView, picture: Picture, people: People) -> str:
    """So that nobody has to find out why a run stands still that was at work before."""
    other = picture.by_uid(run.interrupted_by)
    if run.for_its_share:
        owner = people.unit(other.queue) if other else "Another unit"
        by = f"{owner} needed GPUs of its own share again"
    elif other and (name := people.run(other.run_id, run.run_id)):
        by = f"the more urgent run “{name}” took its GPU"
    else:
        by = "a more urgent run took its GPU"
    times = "" if run.interruptions == 1 else f" for the {_ordinal(run.interruptions)} time"
    words = f"It was interrupted{times}, because {by}. It goes on from its last checkpoint."
    if run.interruptions >= MOST_INTERRUPTIONS:
        words += " When it works again, no other run of its unit can interrupt it."
    return words


def _ordinal(number: int) -> str:
    return {2: "second", 3: "third"}.get(number, f"{number}th")


def _waits(run: RunView, picture: Picture, people: People, capacity: int) -> tuple[str, str | None]:
    unit = people.unit(run.queue)
    share = picture.shares.get(run.queue, Share(gpus=0))
    used = picture.in_use().get(run.queue, 0)
    waiting = in_order(
        [o for o in picture.runs.values() if o.queue == run.queue and not o.has_gpus]
    )
    place = next((i for i, other in enumerate(waiting) if other.run_id == run.run_id), 0)
    if capacity == 0 and not used:
        return (
            "The cluster has no GPU for runs now.",
            "Ask the administrator of the cluster whether its GPU servers are on.",
        )
    if place:
        first = people.run(waiting[0].run_id, run.run_id)
        if place == 1:
            runs = f"“{first}” is" if first else "One run is"
        else:
            runs = f"{place} runs, first “{first}”, are" if first else f"{place} runs are"
        return f"{runs} before it in the queue of {unit}.", None
    if share.is_held:
        return (
            f"The share of {unit} was made smaller. It starts when enough of its runs have ended.",
            None,
        )
    whose = f"{unit} uses {used} of its {gpus(share.gpus)}"
    if share.gpus == 0:
        whose = f"{unit} has no GPUs of its own"
    return (
        f"It is the next one of {unit}. {whose}, and the others are in use.",
        None
        if share.gpus
        else "An administrator can give the unit a share under Compute, Cluster.",
    )


def gpus(count: int) -> str:
    return "1 GPU" if count == 1 else f"{count} GPUs"


_IMAGE = {"ErrImagePull", "ImagePullBackOff", "InvalidImageName", "ErrImageNeverPull"}


def _starts(run: RunView) -> tuple[str, str | None]:
    """Its turn has come, and the cluster makes a place for it."""
    pod = run.pods[0] if run.pods else None
    if pod is None:
        return "It is its turn. The cluster prepares its place.", None
    if pod.is_leaving:
        return "The cluster moves it to another place.", None
    if pod.waits_for in _IMAGE:
        return (
            "It is its turn, but the cluster cannot load the image that runs use.",
            "Ask the administrator of this server to check `cluster.image` and the access to its "
            "registry.",
        )
    if pod.waits_for == "Unschedulable" or (pod.phase == "Pending" and not pod.is_placed):
        return (
            "It is its turn, but no GPU is free yet. An interrupted run may still save its "
            "checkpoint, or a server of the cluster is down.",
            None,
        )
    if pod.is_usable:
        return "Its place is ready and connects to the app.", None
    return "It is its turn. The cluster prepares its place.", None


def out_of_reach(pod: Pod, address: str) -> tuple[str, str]:
    """The pod runs, and nobody has heard from it."""
    return (
        f"Its place in the cluster is ready, but it does not reach the app at {address}.",
        "Ask the administrator whether a network policy of the cluster forbids it. The log of "
        f"the pod {pod.name} says more.",
    )


# --- when it starts --------------------------------------------------------


def starts(
    picture: Picture, seconds_left: Mapping[str, float | None], capacity: int
) -> dict[str, float | None]:
    """In how many seconds each waiting run probably starts: play through what happens when no
    new run comes. A run whose end nobody knows counts as one that goes on for ever, so None
    means that it stands in the way."""
    names = itertools.count()
    ends: list[tuple[float, int, RunView]] = []
    used: dict[str, int] = {}
    free = capacity
    for run in picture.runs.values():
        if run.has_gpus:
            free -= run.gpus
            used[run.queue] = used.get(run.queue, 0) + run.gpus
            left = seconds_left.get(run.run_id)
            if left is not None:
                heapq.heappush(ends, (left, next(names), run))
    waiting = in_order([run for run in picture.runs.values() if not run.has_gpus])
    found: dict[str, float | None] = {run.run_id: None for run in waiting}
    now = 0.0
    while waiting:
        begins = _next_one(waiting, used, picture.shares, free)
        if begins is not None:
            waiting.remove(begins)
            free -= begins.gpus
            used[begins.queue] = used.get(begins.queue, 0) + begins.gpus
            found[begins.run_id] = now
            left = seconds_left.get(begins.run_id)
            if left is not None:
                heapq.heappush(ends, (now + left, next(names), begins))
        elif ends:
            now, _, done = heapq.heappop(ends)
            free += done.gpus
            used[done.queue] -= done.gpus
        else:
            break
    return found


def _next_one(
    waiting: Sequence[RunView],
    used: Mapping[str, int],
    shares: Mapping[str, Share],
    free: int,
) -> RunView | None:
    """Only the first one of each queue can start. Units with room in their share come first."""
    heads: dict[str, RunView] = {}
    for run in waiting:
        heads.setdefault(run.queue, run)

    def borrows(run: RunView) -> bool:
        share = shares.get(run.queue, Share(gpus=0))
        return used.get(run.queue, 0) + run.gpus > share.gpus

    fitting = [run for run in waiting if heads[run.queue] is run and run.gpus <= free]
    return min(fitting, key=borrows, default=None)


def wanted_class(run: RunView, priority: RunPriority) -> str:
    """A run that was interrupted three times is protected as long as it works."""
    is_protected = run.has_gpus and run.interruptions >= MOST_INTERRUPTIONS
    return PROTECTED if is_protected else priority.value
