"""Choose the camera connection available in this build."""

from importlib.util import find_spec
from pathlib import Path

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, OptionsFlowWithReload
from homeassistant.core import callback
from homeassistant.helpers import selector

from .backend import BackendProtocolError, BackendUnavailable, LocalBackend

from .const import CONF_PRIVATE_DIRECTORY, DOMAIN
from .owner import OwnerSetup
from .paired import InvalidAddress, load_profile, with_lan_address


class IeGeekConfigFlow(OwnerSetup, ConfigFlow, domain=DOMAIN):
    """Set up live video and retain the development service fixture."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return PlaybackOptions()

    async def async_step_user(self, user_input=None):
        # The lab harness supplies a service directory programmatically.
        if (user_input and CONF_PRIVATE_DIRECTORY in user_input) or not find_spec(
            f"{__package__}.runtime"
        ):
            return await self.async_step_service(user_input)
        if user_input is None and len(self.live_options) > 1:
            return self.async_show_menu(step_id="user", menu_options=list(self.live_options))
        return await self.async_step_paired(user_input)

    async def _create_live(self, settings, config, session=None, options=None):
        await self.async_set_unique_id("camera:" + config["device"]["deviceUUID"])
        self._abort_if_unique_id_configured()
        data = {"vendor_live": settings}
        if session is not None:
            data["vendor_session"] = session
        return self.async_create_entry(title="ieGeek live (vendor signaling)", data=data, options=options or {})

    async def async_step_reauth(self, entry_data):
        self._rejected_session = entry_data.get("vendor_session")
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        from .cloud import authorize

        entry = self._get_reauth_entry()
        if not self._rejected_session or entry.data.get("vendor_session") != self._rejected_session:
            return self.async_abort(reason="session_changed")
        errors = {}
        if user_input is not None:
            try:
                saved = await self.hass.async_add_executor_job(
                    authorize, entry.data["vendor_live"], user_input["email"].strip(), user_input["password"])
            except Exception:
                errors["base"] = "reauth_failed"
            else:
                if entry.data.get("vendor_session") != self._rejected_session:
                    return self.async_abort(reason="session_changed")
                return self.async_update_reload_and_abort(entry, data_updates={"vendor_session": saved})
        return self.async_show_form(step_id="reauth_confirm", errors=errors, data_schema=vol.Schema({
            vol.Required("email"): str,
            vol.Required("password"): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)),
        }))

    async def async_step_reconfigure(self, user_input=None):
        """Correct LAN addresses without replacing the paired identity."""
        entry = self._get_reconfigure_entry()
        current = entry.data.get("vendor_live")
        if current is None:
            return self.async_abort(reason="not_standalone")
        if user_input is None:
            self._original_network = current
        errors = {}
        suggested = {"camera_ip": current["camera_ip"]}
        if not current.get("auto_bind"):
            suggested["bind_ip"] = current["bind_ip"]
        if user_input is not None:
            suggested = user_input
            try:
                addresses = await with_lan_address(self.hass, user_input)
            except InvalidAddress as err:
                field, reason = err.args
                errors[field] = reason
            else:
                if entry.data.get("vendor_live") != self._original_network:
                    return self.async_abort(reason="network_changed")
                updated = {**current, **addresses}
                if updated["camera_ip"] != current["camera_ip"]:
                    updated.pop("camera_mac", None)
                if "camera_mac" in updated:
                    updated["auto_bind"] = not user_input.get("bind_ip", "").strip()
                else:
                    updated.pop("auto_bind", None)
                return self.async_update_reload_and_abort(
                    entry, data_updates={"vendor_live": updated},
                    reload_even_if_entry_is_unchanged=False,
                )
        schema = vol.Schema({vol.Required("camera_ip"): str, vol.Optional("bind_ip"): str})
        return self.async_show_form(
            step_id="reconfigure", errors=errors,
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
        )

    async def async_step_paired(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                settings = await with_lan_address(self.hass, user_input)
                config = await self.hass.async_add_executor_job(load_profile, settings)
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
                return await self._create_live(settings, config)
        schema = vol.Schema({
            vol.Required("profile_path"): str,
            vol.Required("camera_ip"): str,
            vol.Optional("bind_ip"): str,
        })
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


class PlaybackOptions(OptionsFlowWithReload):
    async def async_step_init(self, user_input=None):
        if "vendor_live" not in self.config_entry.data:
            return self.async_abort(reason="not_standalone")
        from .cloud import phone_choices, push_in_use

        current = self.config_entry
        errors = {}
        enabled = "vendor_session" in current.data
        if user_input is not None:
            values = dict(user_input)
            email = values.pop("email", "").strip()
            password = values.pop("password", "")
            refresh = values.pop("refresh_features", False)
            data = dict(current.data)
            if (not values.get("vendor") and values.get("motion_phone", "off") != "off"
                    and not enabled):
                errors["motion_phone"] = "phone_requires_vendor"
            if values.get("vendor"):
                if values.get("motion_alerts") and not values.get("motion_push"):
                    errors["motion_alerts"] = "motion_required"
                elif values.get("motion_phone", "off") != "off" and not values.get("motion_push"):
                    errors["motion_phone"] = "motion_required"
                elif email or password or not enabled:
                    if not email or not password:
                        errors["base"] = "login_required"
                    else:
                        from .cloud import authorize
                        try:
                            session = await self.hass.async_add_executor_job(
                                authorize, data["vendor_live"], email, password)
                            # DHCP may update the route while authentication is running.
                            data = dict(current.data, vendor_session=session)
                        except Exception:
                            errors["base"] = "login_failed"
                elif refresh:
                    from .cloud import refresh_features
                    saved = data["vendor_session"]
                    try:
                        flags = await self.hass.async_add_executor_job(
                            refresh_features, data["vendor_live"], saved)
                        if current.data.get("vendor_session") != saved:
                            raise ValueError
                        data = dict(current.data, vendor_session=dict(saved, **flags))
                    except Exception:
                        errors["base"] = "features_failed"
                if not errors and values.get("motion_push"):
                    if push_in_use(self.hass.config_entries.async_entries(DOMAIN),
                                   data["vendor_session"], current):
                        errors["base"] = "push_in_use"
            else:
                data.pop("vendor_session", None)
                values.pop("motion_phone", None)
                for key in ("motion_push", "motion_alerts", "vendor_controls"):
                    values[key] = False
            if not errors:
                if data != dict(current.data):
                    self.hass.config_entries.async_update_entry(current, data=data)
                    values["revision"] = current.options.get("revision", 0) + 1
                else:
                    values["revision"] = current.options.get("revision", 0)
                return self.async_create_entry(title="", data=values)
        defaults = user_input or current.options
        return self.async_show_form(step_id="init", errors=errors, data_schema=vol.Schema({
            vol.Required("playback", default=defaults.get(
                "playback", "hls" if defaults.get("use_hls") else "auto"
            )): selector.SelectSelector(selector.SelectSelectorConfig(
                options=["auto", "webrtc", "hls"], translation_key="playback",
            )),
            vol.Required("talk", default=defaults.get("talk", False)): bool,
            vol.Required("live_audio", default=defaults.get("live_audio", False)): bool,
            vol.Required("vendor", default=defaults.get("vendor", enabled)): bool,
            vol.Optional("email"): str,
            vol.Optional("password"): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)),
            vol.Required("motion_push", default=defaults.get("motion_push", False)): bool,
            vol.Required("motion_alerts", default=defaults.get("motion_alerts", False)): bool,
            vol.Required("motion_phone", default=defaults.get("motion_phone", "off")):
                vol.In(phone_choices(self.hass, current.options.get("motion_phone", "off"))),
            vol.Required("phone_cooldown", default=defaults.get("phone_cooldown", 0)):
                vol.All(vol.Coerce(int), vol.Range(min=0, max=86400)),
            vol.Required("vendor_controls", default=defaults.get("vendor_controls", False)): bool,
            **({vol.Optional("refresh_features", default=False): bool} if enabled else {}),
        }))
