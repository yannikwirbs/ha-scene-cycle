"""Scene Cycle inside a running Home Assistant."""

from datetime import datetime, timedelta

import pytest
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    entity_registry as er,
    issue_registry as ir,
    label_registry as lr,
)
from homeassistant.util import dt as dt_util

from custom_components.scene_cycle.const import DOMAIN

AREA = "living_room"


@pytest.fixture
async def home(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    """A living room with two lights and a few labelled scenes, at 12:00."""
    await hass.config.async_set_time_zone("Europe/Berlin")
    freezer.move_to(datetime(2026, 12, 5, 12, 0, tzinfo=dt_util.get_time_zone("Europe/Berlin")))
    ar.async_get(hass).async_create("Living Room")
    ent_reg = er.async_get(hass)
    labels = lr.async_get(hass)

    def label(name: str) -> str:
        existing = labels.async_get_label_by_name(name)
        return (existing or labels.async_create(name)).label_id

    def add(domain: str, object_id: str, state: str, *label_names: str, name: str | None = None):
        entry = ent_reg.async_get_or_create(domain, "test", object_id, suggested_object_id=object_id)
        ent_reg.async_update_entity(
            entry.entity_id, area_id=AREA, labels={label(n) for n in label_names}
        )
        hass.states.async_set(entry.entity_id, state, {"friendly_name": name or object_id})
        return entry.entity_id

    add("light", "lamp", "off")
    add("scene", "warm", "unknown", "Scene: Cycle", name="10 Warm White")
    add("scene", "cinema", "unknown", "Scene: Cycle", name="20 Cinema")
    add("scene", "evening", "unknown", "Scene: Cycle", "At: 18", name="11 Evening")
    add("scene", "night", "unknown", "At: 22", "From: 21", name="21 Night")
    # A registry entry whose scene was deleted: it has no state.
    ghost = ent_reg.async_get_or_create("scene", "test", "ghost", suggested_object_id="ghost")
    ent_reg.async_update_entity(ghost.entity_id, area_id=AREA, labels={label("Scene: Cycle")})

    calls = {
        "scene": async_mock_service(hass, "scene", "turn_on"),
        "off": async_mock_service(hass, "light", "turn_off"),
        "on": async_mock_service(hass, "light", "turn_on"),
    }
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return calls


async def press(hass: HomeAssistant, **data):
    await hass.services.async_call(DOMAIN, "cycle", {"area": AREA, **data}, blocking=True)


def activate(hass: HomeAssistant, entity_id: str) -> None:
    """What a real scene does when it is switched on: its state becomes the time."""
    hass.states.async_set(entity_id, dt_util.utcnow().isoformat(), {"friendly_name": entity_id})


async def test_evaluate(hass: HomeAssistant, home):
    response = await hass.services.async_call(
        DOMAIN, "evaluate", {"area": AREA}, blocking=True, return_response=True
    )
    assert response["normal"] == ["scene.warm", "scene.cinema"]
    assert response["scheduled"] == ["scene.evening", "scene.night"]
    assert response["current"] is None
    assert "scene.ghost" not in str(response)


async def test_presses(hass: HomeAssistant, home, freezer: FrozenDateTimeFactory):
    await press(hass, mode="normal", allow_off=False)
    assert home["scene"][-1].data["entity_id"] == "scene.warm"
    activate(hass, "scene.warm")
    hass.states.async_set("light.lamp", "on")

    freezer.tick(timedelta(seconds=3))
    await press(hass, mode="normal", allow_off=False)
    assert home["scene"][-1].data["entity_id"] == "scene.cinema"

    activate(hass, "scene.cinema")
    freezer.tick(timedelta(seconds=30))
    await press(hass, mode="normal", allow_off=True)
    assert len(home["off"]) == 1


async def test_late_press_on_first_scene_goes_to_second(hass: HomeAssistant, home, freezer):
    activate(hass, "scene.warm")
    hass.states.async_set("light.lamp", "on")
    freezer.tick(timedelta(minutes=5))
    await press(hass, mode="normal", allow_off=False)
    assert home["scene"][-1].data["entity_id"] == "scene.cinema"


async def test_at_time_switches_only_with_lights_on(hass: HomeAssistant, home, freezer):
    hass.states.async_set("light.lamp", "on")
    freezer.move_to(datetime(2026, 12, 5, 18, 0, 1, tzinfo=dt_util.get_default_time_zone()))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert [c.data for c in home["scene"]] == [{"entity_id": "scene.evening", "transition": 5}]

    hass.states.async_set("light.lamp", "off")
    freezer.move_to(datetime(2026, 12, 5, 22, 0, 1, tzinfo=dt_util.get_default_time_zone()))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(home["scene"]) == 1


async def test_label_problem_becomes_repair_issue(hass: HomeAssistant, home, freezer):
    labels = lr.async_get(hass)
    bad = labels.async_create("At: 25")
    er.async_get(hass).async_update_entity("scene.cinema", labels={bad.label_id})
    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, "time_label_scene.cinema")

    er.async_get(hass).async_update_entity("scene.cinema", labels=set())
    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, "time_label_scene.cinema") is None
