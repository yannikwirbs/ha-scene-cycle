"""The scene rules, free of Home Assistant so they can be tested on their own.

A scene takes part through labels:
- "Scene: Cycle": a normal scene, cycled by the scene buttons.
- "At: <time>": a scheduled scene that switches on by itself at that time.
- "From: <time>": a scheduled scene the buttons offer first from that time on.
  Without From, At counts for both.

<time> is HH, HH:MM, or sunrise/sunset with an optional offset such as
sunset+30m, sunrise-1h or sunset+1h30m.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

CYCLE_LABEL = "Scene: Cycle"
FROM = "From"
AT = "At"
CYCLE_WINDOW = timedelta(seconds=10)

_TIME_LABEL = re.compile(
    r"^(?:From|At): (?:"
    r"(sunrise|sunset)(?:([+-])(?=\d)(?:(\d+)h)?(?:(\d+)m)?)?"
    r"|([01]?\d|2[0-3])(?::([0-5]\d))?"
    r")$"
)
_PRIO = re.compile(r"^(\d+) ")


@dataclass(frozen=True)
class Scene:
    """A scene as the rules see it."""

    entity_id: str
    name: str
    labels: frozenset[str]


@dataclass(frozen=True)
class Problem:
    """A scene whose time labels cannot be used today."""

    entity_id: str
    name: str
    message: str


@dataclass(frozen=True)
class Evaluation:
    """The scene order of one area at one moment."""

    scheduled: list[str] = field(default_factory=list)
    current: str | None = None
    auto: str | None = None
    normal: list[str] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    at_times: dict[str, datetime] = field(default_factory=dict)
    from_times: dict[str, datetime] = field(default_factory=dict)

    def as_dict(self) -> dict:
        """Return the evaluation as plain data for a service response."""
        return {
            "scheduled": self.scheduled,
            "current": self.current,
            "auto": self.auto,
            "normal": self.normal,
            "problems": [
                {"entity_id": p.entity_id, "name": p.name, "message": p.message}
                for p in self.problems
            ],
        }


def _prio_key(scene: Scene) -> tuple:
    """Numbered scenes first, by number, then the rest by name."""
    match = _PRIO.match(scene.name)
    return (0, int(match.group(1)), scene.name) if match else (1, 0, scene.name)


def _parse(
    label: str, midnight: datetime, sun: dict[str, datetime | None]
) -> datetime | str:
    """Return today's time of a From/At label, or why it cannot be used."""
    kind = label.split(":", 1)[0]
    match = _TIME_LABEL.match(label)
    if not match:
        return (
            f'has an unreadable label "{label}". Use {kind}: HH, HH:MM or '
            "sunrise/sunset with an offset like +30m, -1h, +1h30m."
        )
    event, sign, hours, minutes, hh, mm = match.groups()
    if event:
        base = sun.get(event)
        if base is None:
            return f'has "{label}", but there is no {event} today.'
        offset = timedelta(hours=int(hours or 0), minutes=int(minutes or 0))
        when = base - offset if sign == "-" else base + offset
    else:
        when = midnight + timedelta(hours=int(hh), minutes=int(mm or 0))
    if when.date() != midnight.date():
        return (
            f"has a time outside today ({label} = {when:%d.%m. %H:%M}). "
            "It is skipped today. Adjust its label."
        )
    return when


def evaluate(
    scenes: list[Scene], now: datetime, sun: dict[str, datetime | None]
) -> Evaluation:
    """Work out the scene order for the scenes of one area.

    `now` and the sun times must be local, timezone-aware datetimes of the
    same day; `sun` maps "sunrise" and "sunset" to today's times (None if the
    sun does not rise or set today).
    """
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    normal: list[Scene] = []
    scheduled: list[tuple[datetime, tuple, Scene]] = []
    at: list[tuple[datetime, tuple, Scene]] = []
    problems: list[Problem] = []
    at_times: dict[str, datetime] = {}
    from_times: dict[str, datetime] = {}

    for scene in scenes:
        times: dict[str, datetime] = {}
        message = ""
        for kind in (FROM, AT):
            found = sorted(lbl for lbl in scene.labels if lbl.startswith(f"{kind}:"))
            if len(found) > 1:
                message = message or (
                    f"has more than one {kind} label ({', '.join(found)})."
                )
            elif found:
                result = _parse(found[0], midnight, sun)
                if isinstance(result, str):
                    message = message or result
                else:
                    times[kind] = result
        if message:
            problems.append(Problem(scene.entity_id, scene.name, message))
            continue
        if not times:
            if CYCLE_LABEL in scene.labels:
                normal.append(scene)
            continue
        key = _prio_key(scene)
        valid_from = times.get(FROM, times.get(AT))
        scheduled.append((valid_from, key, scene))
        from_times[scene.entity_id] = valid_from
        if AT in times:
            at.append((times[AT], key, scene))
            at_times[scene.entity_id] = times[AT]

    scheduled.sort(key=lambda item: (item[0].time(), item[1]))
    started = [item for item in scheduled if item[0] <= now]
    if started:
        latest = started[-1][0].time()
        first = sum(1 for item in scheduled if item[0].time() < latest)
    else:
        first = 0
    ids = [item[2].entity_id for item in scheduled]

    at.sort(key=lambda item: (item[0].time(), item[1]))
    at_started = [item for item in at if item[0] <= now]
    auto = None
    if at_started:
        latest_at = at_started[-1][0].time()
        auto = next(i[2].entity_id for i in at_started if i[0].time() == latest_at)

    return Evaluation(
        scheduled=ids[first:] + ids[:first],
        current=ids[first] if started else None,
        auto=auto,
        normal=[s.entity_id for s in sorted(normal, key=_prio_key)],
        problems=problems,
        at_times=at_times,
        from_times=from_times,
    )


def cycle_list(evaluation: Evaluation, mode: str) -> list[str]:
    """The scenes a button steps through.

    all = the scheduled scene valid now (if any), then the normal ones;
    scheduled = all scheduled scenes from the current one on, or the normal
    ones if the area has none; normal = only the normal ones.
    """
    if mode == "scheduled":
        return evaluation.scheduled or evaluation.normal
    if mode == "normal":
        return evaluation.normal
    return ([evaluation.current] if evaluation.current else []) + evaluation.normal


@dataclass(frozen=True)
class Press:
    """What a button press does: start `scene`, or switch the area on/off."""

    scene: str | None = None
    lights: str | None = None  # "on", "off" or None


def press(
    cycle: list[str],
    area_scenes: list[str],
    activated: dict[str, datetime | None],
    any_light_on: bool,
    allow_off: bool,
    now: datetime,
) -> Press:
    """Decide what one press of a scene button does.

    A press within the cycle window after the last scene change goes to the
    next scene. Otherwise, with all lights off, it starts the first scene; with
    lights on it switches the area off (allow_off) or starts the first scene,
    or the second if the first is already the area's last activated scene.
    An area without scenes simply toggles its lights.
    """

    def most_recent(ids: list[str]) -> tuple[str | None, datetime | None]:
        best: tuple[str | None, datetime | None] = (None, None)
        for entity_id in ids:
            when = activated.get(entity_id)
            if when is not None and (best[1] is None or when > best[1]):
                best = (entity_id, when)
        return best

    if not cycle:
        return Press(lights="off" if any_light_on and allow_off else "on")
    last, last_time = most_recent(cycle)
    if last is not None and last_time is not None and now - last_time < CYCLE_WINDOW:
        return Press(scene=cycle[(cycle.index(last) + 1) % len(cycle)])
    if not any_light_on:
        return Press(scene=cycle[0])
    if not allow_off:
        latest, _ = most_recent(area_scenes)
        if latest == cycle[0] and len(cycle) > 1:
            return Press(scene=cycle[1])
        return Press(scene=cycle[0])
    return Press(lights="off")
