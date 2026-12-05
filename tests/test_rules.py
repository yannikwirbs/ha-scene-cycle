"""Tests for the scene rules, one case per rule we agreed on."""

from datetime import datetime, timedelta, timezone

from custom_components.scene_cycle.rules import (
    Evaluation,
    Scene,
    cycle_list,
    evaluate,
    press,
)

TZ = timezone(timedelta(hours=1))
SUN = {
    "sunrise": datetime(2026, 12, 5, 8, 0, tzinfo=TZ),
    "sunset": datetime(2026, 12, 5, 15, 55, tzinfo=TZ),
}


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 5, hour, minute, tzinfo=TZ)


def scene(entity: str, name: str, *labels: str) -> Scene:
    return Scene(f"scene.{entity}", name, frozenset(labels))


LIVING_ROOM = [
    scene("warm_white", "10 Warm White", "Scene: Cycle"),
    scene("cinema", "20 Cinema", "Scene: Cycle"),
    scene("sexy", "30 Sexy", "Scene: Cycle"),
    scene("max", "Max", ),
    scene("bright", "11 Christmas Bright", "Scene: Cycle", "At: sunset"),
    scene("dark", "21 Christmas Dark", "Scene: Cycle", "At: 21:00", "From: 20"),
    scene("late", "30 23:00 Scene", "Scene: Cycle", "At: 23"),
]


class TestNormalScenes:
    def test_sorted_by_number_then_unnumbered_by_name(self):
        scenes = [
            scene("b", "Beta", "Scene: Cycle"),
            scene("x", "20 X", "Scene: Cycle"),
            scene("a", "Alpha", "Scene: Cycle"),
            scene("y", "10 Y", "Scene: Cycle"),
        ]
        ev = evaluate(scenes, at(12), SUN)
        assert ev.normal == ["scene.y", "scene.x", "scene.a", "scene.b"]

    def test_scene_without_cycle_label_is_ignored(self):
        ev = evaluate(LIVING_ROOM, at(12), SUN)
        assert "scene.max" not in ev.normal + ev.scheduled

    def test_scheduled_scenes_are_not_normal(self):
        ev = evaluate(LIVING_ROOM, at(12), SUN)
        assert ev.normal == ["scene.warm_white", "scene.cinema", "scene.sexy"]


class TestScheduledOrder:
    def test_before_first_from_starts_with_earliest(self):
        ev = evaluate(LIVING_ROOM, at(12), SUN)
        assert ev.scheduled == ["scene.bright", "scene.dark", "scene.late"]
        assert ev.current is None

    def test_starts_with_scene_valid_now_and_wraps(self):
        ev = evaluate(LIVING_ROOM, at(22), SUN)
        assert ev.scheduled == ["scene.dark", "scene.late", "scene.bright"]
        assert ev.current == "scene.dark"

    def test_from_overrides_at_for_buttons(self):
        ev = evaluate(LIVING_ROOM, at(20, 30), SUN)
        assert ev.current == "scene.dark"

    def test_at_counts_as_from_when_from_is_missing(self):
        ev = evaluate(LIVING_ROOM, at(16), SUN)
        assert ev.current == "scene.bright"

    def test_day_begins_at_midnight(self):
        ev = evaluate(LIVING_ROOM, at(1), SUN)
        assert ev.scheduled[0] == "scene.bright"
        assert ev.current is None

    def test_equal_times_go_by_priority(self):
        scenes = [
            scene("second", "20 B", "At: 18"),
            scene("first", "10 A", "At: 18"),
        ]
        ev = evaluate(scenes, at(19), SUN)
        assert ev.scheduled == ["scene.first", "scene.second"]
        assert ev.current == "scene.first"
        assert ev.auto == "scene.first"

    def test_sun_offset(self):
        scenes = [scene("s", "S", "From: sunset+30m")]
        ev = evaluate(scenes, at(16, 24), SUN)
        assert ev.current is None
        assert ev.from_times["scene.s"] == at(16, 25)


class TestAuto:
    def test_latest_passed_at_time(self):
        assert evaluate(LIVING_ROOM, at(21, 5), SUN).auto == "scene.dark"

    def test_from_alone_never_switches_by_itself(self):
        scenes = [scene("only_from", "X", "From: 10")]
        assert evaluate(scenes, at(12), SUN).auto is None

    def test_from_before_at_does_not_switch_yet(self):
        assert evaluate(LIVING_ROOM, at(20, 30), SUN).auto == "scene.bright"

    def test_nothing_before_first_at(self):
        assert evaluate(LIVING_ROOM, at(10), SUN).auto is None


class TestProblems:
    def test_two_labels_of_one_kind(self):
        scenes = [scene("s", "S", "At: 10", "At: 11")]
        ev = evaluate(scenes, at(12), SUN)
        assert "more than one At label" in ev.problems[0].message
        assert ev.scheduled == []

    def test_unreadable_label(self):
        ev = evaluate([scene("s", "S", "From: dusk")], at(12), SUN)
        assert "unreadable" in ev.problems[0].message

    def test_time_outside_today(self):
        ev = evaluate([scene("s", "S", "At: sunrise-9h")], at(12), SUN)
        assert "outside today" in ev.problems[0].message
        assert ev.scheduled == []

    def test_hour_24_is_not_a_start(self):
        ev = evaluate([scene("s", "S", "At: 24")], at(12), SUN)
        assert "unreadable" in ev.problems[0].message


class TestCycleList:
    ev = Evaluation(
        scheduled=["scene.dark", "scene.late"],
        current="scene.dark",
        normal=["scene.warm", "scene.cinema"],
    )

    def test_modes(self):
        assert cycle_list(self.ev, "scheduled") == ["scene.dark", "scene.late"]
        assert cycle_list(self.ev, "normal") == ["scene.warm", "scene.cinema"]
        assert cycle_list(self.ev, "all") == ["scene.dark", "scene.warm", "scene.cinema"]

    def test_scheduled_falls_back_to_normal(self):
        ev = Evaluation(normal=["scene.warm"])
        assert cycle_list(ev, "scheduled") == ["scene.warm"]

    def test_all_without_current_is_normal(self):
        ev = Evaluation(scheduled=["scene.dark"], normal=["scene.warm"])
        assert cycle_list(ev, "all") == ["scene.warm"]


class TestPress:
    cycle = ["scene.a", "scene.b", "scene.c"]
    area = cycle + ["scene.max"]

    def test_quick_press_goes_to_next_and_wraps(self):
        p = press(self.cycle, self.area, {"scene.c": at(20) - timedelta(seconds=3)},
                  True, False, at(20))
        assert p.scene == "scene.a"

    def test_all_off_starts_first(self):
        p = press(self.cycle, self.area, {}, False, False, at(20))
        assert p.scene == "scene.a"

    def test_late_press_with_first_on_goes_to_second(self):
        p = press(self.cycle, self.area, {"scene.a": at(19)}, True, False, at(20))
        assert p.scene == "scene.b"

    def test_late_press_after_other_scene_starts_first(self):
        activated = {"scene.a": at(19), "scene.max": at(19, 30)}
        p = press(self.cycle, self.area, activated, True, False, at(20))
        assert p.scene == "scene.a"

    def test_late_press_switches_off_when_allowed(self):
        p = press(self.cycle, self.area, {"scene.a": at(19)}, True, True, at(20))
        assert p.lights == "off" and p.scene is None

    def test_quick_press_beats_allow_off(self):
        p = press(self.cycle, self.area, {"scene.a": at(20) - timedelta(seconds=9)},
                  True, True, at(20))
        assert p.scene == "scene.b"

    def test_area_without_scenes_toggles(self):
        assert press([], [], {}, False, True, at(20)).lights == "on"
        assert press([], [], {}, True, True, at(20)).lights == "off"
