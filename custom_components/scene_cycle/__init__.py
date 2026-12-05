"""Scene Cycle: Hue-style scene buttons and timed scenes, driven by scene labels."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_AREA_ID, ATTR_ENTITY_ID, SUN_EVENT_SUNRISE, SUN_EVENT_SUNSET
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import (
    area_registry as ar,
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
    label_registry as lr,
)
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.event import async_track_point_in_time, async_track_time_change
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.helpers.sun import get_astral_event_date
from homeassistant.util import dt as dt_util

from .const import AUTO_TRANSITION, DOMAIN, ISSUE_TIME_LABEL
from .rules import Evaluation, Scene, cycle_list, evaluate, press

_LOGGER = logging.getLogger(__name__)

CYCLE_SCHEMA = vol.Schema(
    {
        vol.Required("area"): cv.string,
        vol.Optional("mode", default="all"): vol.In(["all", "scheduled", "normal"]),
        vol.Optional("allow_off", default=True): cv.boolean,
        vol.Optional("transition", default=1): vol.All(vol.Coerce(float), vol.Range(0, 300)),
    }
)
EVALUATE_SCHEMA = vol.Schema({vol.Optional("area"): cv.string})


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Start the scene manager and register its actions."""
    manager = SceneCycle(hass)
    await manager.async_start()
    entry.runtime_data = manager
    entry.async_on_unload(manager.async_stop)

    hass.services.async_register(DOMAIN, "cycle", manager.async_handle_cycle, CYCLE_SCHEMA)
    hass.services.async_register(
        DOMAIN,
        "evaluate",
        manager.async_handle_evaluate,
        EVALUATE_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Remove the actions; the manager stops through async_on_unload."""
    hass.services.async_remove(DOMAIN, "cycle")
    hass.services.async_remove(DOMAIN, "evaluate")
    return True


class SceneCycle:
    """Reads scene labels, answers button presses and switches scenes at their At time."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._store: Store[dict[str, str]] = Store(hass, 1, f"{DOMAIN}.last_auto")
        self._last_auto: dict[str, str] = {}
        self._press_lock = asyncio.Lock()
        self._timers: list[CALLBACK_TYPE] = []
        self._unsubs: list[CALLBACK_TYPE] = []
        self._refresher = Debouncer(
            hass, _LOGGER, cooldown=1, immediate=False, function=self.async_refresh
        )

    # Lifecycle

    async def async_start(self) -> None:
        self._last_auto = await self._store.async_load() or {}

        @callback
        def _changed(_event: Event) -> None:
            self._refresher.async_schedule_call()

        for event in (
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            dr.EVENT_DEVICE_REGISTRY_UPDATED,
            lr.EVENT_LABEL_REGISTRY_UPDATED,
            ar.EVENT_AREA_REGISTRY_UPDATED,
        ):
            self._unsubs.append(self.hass.bus.async_listen(event, _changed))

        async def _new_day(_now: datetime) -> None:
            await self.async_refresh()

        self._unsubs.append(
            async_track_time_change(self.hass, _new_day, hour=0, minute=0, second=10)
        )
        self._unsubs.append(async_at_started(self.hass, self._async_started))

    async def _async_started(self, _hass: HomeAssistant) -> None:
        await self.async_refresh()

    @callback
    def async_stop(self) -> None:
        self._refresher.async_shutdown()
        for unsub in self._unsubs + self._timers:
            unsub()
        self._unsubs.clear()
        self._timers.clear()

    async def async_refresh(self) -> None:
        """Re-read all scenes: report label problems, catch up and plan the At times."""
        evaluations = {area: self.evaluate_area(area) for area in self._scene_areas()}
        self._report_problems(evaluations)
        await self._async_apply_auto(evaluations)
        self._schedule(evaluations)

    # Reading Home Assistant

    def _area_of(self, entry: er.RegistryEntry) -> str | None:
        if entry.area_id or not entry.device_id:
            return entry.area_id
        device = dr.async_get(self.hass).async_get(entry.device_id)
        return device.area_id if device else None

    def _entries(self, domain: str, area: str | None = None) -> list[er.RegistryEntry]:
        return [
            entry
            for entry in er.async_get(self.hass).entities.values()
            if entry.domain == domain
            and entry.disabled_by is None
            and (area is None or self._area_of(entry) == area)
        ]

    def _scene_areas(self) -> set[str]:
        areas = {self._area_of(entry) for entry in self._entries("scene")}
        return {area for area in areas if area}

    def _area_scenes(self, area: str) -> list[Scene]:
        labels = lr.async_get(self.hass)
        scenes = []
        for entry in self._entries("scene", area):
            state = self.hass.states.get(entry.entity_id)
            if state is None:
                continue  # a registry entry whose scene no longer exists
            names = {
                label.name
                for label_id in entry.labels
                if (label := labels.async_get_label(label_id))
            }
            scenes.append(Scene(entry.entity_id, state.name, frozenset(names)))
        return scenes

    def _any_light_on(self, area: str) -> bool:
        return any(
            self.hass.states.is_state(entry.entity_id, "on")
            for entry in self._entries("light", area)
        )

    def _sun_times(self, now: datetime) -> dict[str, datetime | None]:
        times = {}
        for event in (SUN_EVENT_SUNRISE, SUN_EVENT_SUNSET):
            when = get_astral_event_date(self.hass, event, now.date())
            times[event] = dt_util.as_local(when) if when else None
        return times

    def evaluate_area(self, area: str) -> Evaluation:
        now = dt_util.now()
        return evaluate(self._area_scenes(area), now, self._sun_times(now))

    # Timed scenes

    async def _async_apply_auto(self, evaluations: dict[str, Evaluation]) -> None:
        """Switch each room to the scene whose At time passed last, once.

        Only rooms whose lights are on are switched; a room seen for the first
        time is only noted, so installing the integration switches nothing.
        """
        changed = False
        for area, evaluation in evaluations.items():
            auto = evaluation.auto or ""
            if area not in self._last_auto:
                self._last_auto[area] = auto
                changed = True
                continue
            if auto == self._last_auto[area]:
                continue
            if auto and self._any_light_on(area):
                await self.hass.services.async_call(
                    "scene",
                    "turn_on",
                    {ATTR_ENTITY_ID: auto, "transition": AUTO_TRANSITION},
                    blocking=True,
                )
            self._last_auto[area] = auto
            changed = True
        if changed:
            self._store.async_delay_save(lambda: dict(self._last_auto), 5)

    @callback
    def _schedule(self, evaluations: dict[str, Evaluation]) -> None:
        for cancel in self._timers:
            cancel()
        self._timers.clear()
        now = dt_util.now()
        upcoming = {
            when
            for evaluation in evaluations.values()
            for when in evaluation.at_times.values()
            if when > now
        }

        async def _at_time(_now: datetime) -> None:
            evaluations = {area: self.evaluate_area(area) for area in self._scene_areas()}
            await self._async_apply_auto(evaluations)

        self._timers = [async_track_point_in_time(self.hass, _at_time, when) for when in upcoming]

    @callback
    def _report_problems(self, evaluations: dict[str, Evaluation]) -> None:
        current = {
            f"{ISSUE_TIME_LABEL}_{problem.entity_id}": problem
            for evaluation in evaluations.values()
            for problem in evaluation.problems
        }
        for issue_id, problem in current.items():
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_TIME_LABEL,
                translation_placeholders={
                    "name": problem.name,
                    "entity_id": problem.entity_id,
                    "message": problem.message,
                },
            )
        for domain, issue_id in list(ir.async_get(self.hass).issues):
            if domain == DOMAIN and issue_id not in current:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    # Actions

    def _check_area(self, area: str) -> None:
        if ar.async_get(self.hass).async_get_area(area) is None:
            raise ServiceValidationError(f"Unknown area: {area}")

    async def async_handle_cycle(self, call: ServiceCall) -> None:
        """One press of a scene button; presses are handled one after another."""
        area = call.data["area"]
        self._check_area(area)
        async with self._press_lock:
            scenes = self._area_scenes(area)
            cycle = cycle_list(self.evaluate_area(area), call.data["mode"])
            activated = {}
            for scene in scenes:
                state = self.hass.states.get(scene.entity_id)
                activated[scene.entity_id] = dt_util.parse_datetime(state.state) if state else None
            result = press(
                cycle,
                [scene.entity_id for scene in scenes],
                activated,
                self._any_light_on(area),
                call.data["allow_off"],
                dt_util.now(),
            )
            if result.scene:
                await self.hass.services.async_call(
                    "scene",
                    "turn_on",
                    {ATTR_ENTITY_ID: result.scene, "transition": call.data["transition"]},
                    blocking=True,
                    context=call.context,
                )
            elif result.lights:
                await self.hass.services.async_call(
                    "light",
                    f"turn_{result.lights}",
                    {ATTR_AREA_ID: area},
                    blocking=True,
                    context=call.context,
                )

    async def async_handle_evaluate(self, call: ServiceCall) -> ServiceResponse:
        """The scene order of one area, or of every area with scenes."""
        if area := call.data.get("area"):
            self._check_area(area)
            return self.evaluate_area(area).as_dict()
        return {
            "areas": {area: self.evaluate_area(area).as_dict() for area in sorted(self._scene_areas())}
        }
