"""One-time account setup for paired cameras."""

import logging

import voluptuous as vol
from homeassistant.helpers import selector

from .paired import InvalidAddress, load_profile, with_lan_address


class OwnerSetup:
    live_options = ("owner", "paired")

    async def async_step_owner(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                settings = await with_lan_address(self.hass, user_input)
                self._choices = await self.hass.async_add_executor_job(owner_choices, settings)
            except InvalidAddress as err:
                field, reason = err.args
                errors[field] = reason
            except Exception:
                # Vendor errors can contain the full account response.
                errors["base"] = "owner_setup_failed"
            else:
                if self._choices:
                    return await self.async_step_camera()
                errors["base"] = "no_cameras"
        schema = vol.Schema({
            vol.Required("email"): str,
            vol.Required("password"): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)),
            vol.Optional("bind_ip"): str,
            vol.Required("camera_ip"): str,
        })
        return self.async_show_form(step_id="owner", errors=errors, data_schema=schema)

    async def async_step_camera(self, user_input=None):
        if user_input is not None:
            _, settings, config = self._choices[user_input["camera"]]
            self._choices.clear()
            return await self._create_live(settings, config)
        labels = {key: item[0] for key, item in self._choices.items()}
        return self.async_show_form(step_id="camera", data_schema=vol.Schema({
            vol.Required("camera"): vol.In(labels),
        }))


def owner_choices(form):
    """Close the session before showing the list. Keep only usable profiles."""
    from cloudedge.client import AppProfile, CloudEdgeClient

    # Pinned to pycloudedge 0.4.0. Its default session cache writes to disk.
    class SetupClient(CloudEdgeClient):
        def _load_session_cache(self):
            return None

        def _save_session_cache(self, session_data):
            pass

    profile = AppProfile(source_app="81", partner_id="81", p2p_brand="81",
                         app_version="5.5.2", app_version_code="552")
    client = SetupClient(form["email"].strip(), form["password"], "GB", "+44",
                         enable_network_ping=False, app_profile=profile)
    client.logger = logging.Logger(__name__, level=logging.CRITICAL + 1)
    try:
        if not client.authenticate():
            raise ValueError
        choices = {}
        # Limit setup to owned cameras. Skip shared homes and enrichment.
        for device in client._get_owned_devices(enhance=False):
            try:
                serial = device["serial_number"]
                settings = dict(bind_ip=form["bind_ip"], camera_ip=form["camera_ip"],
                    identity=dict(serial_number=serial, device_id=device["device_id"],
                                  host_key=device["host_key"], owner_user_id=client.session_data["userID"]))
                config = load_profile(settings)
            except (KeyError, TypeError, ValueError):
                continue
            key = str(len(choices) + 1)
            name = device.get("name") or "Camera"
            choices[key] = (f"{key}. {name} (…{str(serial)[-4:]})", settings, config)
        return choices
    finally:
        client._session.close()
