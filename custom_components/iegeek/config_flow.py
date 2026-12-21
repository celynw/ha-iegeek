"""Choose the camera connection available in this build."""

from importlib.util import find_spec
from pathlib import Path

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow

from .backend import BackendProtocolError, BackendUnavailable, LocalBackend

from .const import CONF_PRIVATE_DIRECTORY, DOMAIN
from .paired import InvalidAddress, load_profile


class IeGeekConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up live video and retain the development service fixture."""

    VERSION = 1
    live_options = ("paired",)

    async def async_step_user(self, user_input=None):
        # The lab harness supplies a service directory programmatically.
        if (user_input and CONF_PRIVATE_DIRECTORY in user_input) or not find_spec(
            f"{__package__}.runtime"
        ):
            return await self.async_step_service(user_input)
        if user_input is None and len(self.live_options) > 1:
            return self.async_show_menu(step_id="user", menu_options=list(self.live_options))
        return await self.async_step_paired(user_input)

    async def _create_live(self, settings, config):
        await self.async_set_unique_id("camera:" + config["device"]["deviceUUID"])
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title="ieGeek live (vendor signaling)",
                                       data={"vendor_live": settings})

    async def async_step_paired(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                config = await self.hass.async_add_executor_job(load_profile, user_input)
            except InvalidAddress as err:
                field, reason = err.args
                errors[field] = reason
            except OSError:
                errors["profile_path"] = "profile_unreadable"
            except ValueError:
                errors["profile_path"] = "invalid_profile"
            except ImportError:
                errors["base"] = "runtime_missing"
            else:
                return await self._create_live(dict(user_input), config)
        schema = vol.Schema({vol.Required(key): str for key in
                             ("profile_path", "bind_ip", "camera_ip")})
        return self.async_show_form(step_id="paired", errors=errors,
            data_schema=self.add_suggested_values_to_schema(schema, user_input))

    async def async_step_service(self, user_input=None):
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
            step_id="service", data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )
