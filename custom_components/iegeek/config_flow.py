"""Connect a Home Assistant entry to a local ieGeek backend."""

from pathlib import Path

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow

from .backend import BackendProtocolError, BackendUnavailable, LocalBackend

from .const import CONF_PRIVATE_DIRECTORY, DOMAIN


class IeGeekConfigFlow(ConfigFlow, domain=DOMAIN):
    """Configure the NAS path visible to Home Assistant."""

    VERSION = 1

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            path = Path(user_input[CONF_PRIVATE_DIRECTORY])
            if not path.is_absolute():
                errors[CONF_PRIVATE_DIRECTORY] = "invalid_path"
            else:
                try:
                    path = await self.hass.async_add_executor_job(path.resolve)
                    status = await self.hass.async_add_executor_job(LocalBackend(path).status)
                except (BackendUnavailable, BackendProtocolError, OSError, ValueError):
                    errors["base"] = "cannot_connect"
                else:
                    data = {CONF_PRIVATE_DIRECTORY: str(path)}
                    self._async_abort_entries_match(data)
                    if status.camera_id:
                        await self.async_set_unique_id(f"camera:{status.camera_id}")
                    else:
                        await self.async_set_unique_id(f"path:{path}")
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(title="ieGeek ZS-GX3S", data=data)

        schema = vol.Schema({vol.Required(CONF_PRIVATE_DIRECTORY): str})
        return self.async_show_form(
            step_id="user", data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )
