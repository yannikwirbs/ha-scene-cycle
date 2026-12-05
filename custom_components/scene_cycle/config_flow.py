"""Config flow for Scene Cycle: one entry, nothing to configure."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

from .const import DOMAIN


class SceneCycleConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add Scene Cycle; all settings live in scene labels."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title="Scene Cycle", data={})
        return self.async_show_form(step_id="user")
