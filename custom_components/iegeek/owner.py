"""One-time account setup for paired cameras."""

import re

import voluptuous as vol
from homeassistant.helpers import selector

from .cloud import account, camera_session, phone_choices, push_in_use
from .paired import InvalidAddress, _address, load_profile, with_lan_address


def candidate(info):
    """The radio prefix alone also matches unrelated devices."""
    try:
        _address({"camera_ip": info.ip}, "camera_ip")
    except InvalidAddress:
        return False
    return bool(re.fullmatch("dc1ed5[0-9a-f]{6}", info.macaddress)
                and re.fullmatch("[0-9]{9}", info.hostname))


class OwnerSetup:
    live_options = ("owner", "paired", "pair")
    _pair_session = None
    _suggestion = None
    _candidate_ips = ()

    async def async_step_pair(self, user_input=None):
        from .pairing import setup_token

        errors = {}
        if user_input is not None:
            try:
                self._setup_token, self._pair_session = await self.hass.async_add_executor_job(
                    setup_token, user_input["email"], user_input["password"])
            except Exception:
                errors["base"] = "token_failed"
            else:
                self._pair_email = user_input["email"].strip()
                return await self.async_step_wifi()
        return self.async_show_form(step_id="pair", errors=errors, data_schema=vol.Schema({
            vol.Required("email"): str,
            vol.Required("password"): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)),
        }))

    async def async_step_wifi(self, user_input=None):
        from .backend.provisioning import ProvisioningError, owner_payload

        errors = {}
        if user_input is not None:
            try:
                ssid = user_input["ssid"]
                password = user_input.get("wifi_password", "")
                if len(ssid.encode()) > 32 or len(password.encode()) > 64:
                    raise ProvisioningError
                payload = owner_payload(ssid, password, self._setup_token)
            except (ProvisioningError, UnicodeError):
                errors["base"] = "wifi_invalid"
            else:
                del self._setup_token
                return self.async_show_form(step_id="scan", data_schema=vol.Schema({
                    vol.Optional("qr"): selector.QrCodeSelector(selector.QrCodeSelectorConfig(
                        data=payload, scale=6,
                        error_correction_level=selector.QrErrorCorrectionLevel.MEDIUM)),
                }))
        return self.async_show_form(step_id="wifi", errors=errors, data_schema=vol.Schema({
            vol.Required("ssid"): str,
            vol.Optional("wifi_password"): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)),
        }))

    async def async_step_scan(self, user_input=None):
        return await self.async_step_owner()

    async def async_step_network(self, user_input=None):
        return await self.async_step_owner(user_input)

    async def async_step_dhcp(self, discovery_info):
        info = discovery_info
        if not re.fullmatch("dc1ed5[0-9a-f]{6}", info.macaddress):
            return self.async_abort(reason="not_camera")
        entries = self._async_current_entries()
        for entry in entries:
            current = entry.data.get("vendor_live", {})
            if current.get("camera_mac") != info.macaddress:
                continue
            if current["camera_ip"] != info.ip:
                updated = dict(current, camera_ip=info.ip)
                if updated.get("auto_bind"):
                    updated.pop("bind_ip")
                try:
                    updated = await with_lan_address(self.hass, updated)
                except InvalidAddress:
                    return self.async_abort(reason="not_camera")
                if entry.data.get("vendor_live") != current:
                    return self.async_abort(reason="already_configured")
                self.hass.config_entries.async_update_entry(
                    entry, data={**entry.data, "vendor_live": updated})
                self.hass.config_entries.async_schedule_reload(entry.entry_id)
            return self.async_abort(reason="already_configured")
        if not candidate(info):
            return self.async_abort(reason="not_camera")
        if any(entry.data.get("vendor_live", {}).get("camera_ip") == info.ip
               for entry in entries):
            return self.async_abort(reason="already_configured")
        await self.async_set_unique_id("dhcp:" + info.macaddress)
        self._abort_if_unique_id_configured()
        self.context["title_placeholders"] = {"ip": info.ip}
        self._suggestion = info
        return await self.async_step_owner()

    async def async_step_owner(self, user_input=None):
        errors = {}
        if user_input is None and self._suggestion is None and "dhcp" in self.hass.config.components:
            from homeassistant.components.dhcp import async_discovered_service_info

            configured = [e.data.get("vendor_live", {}) for e in self._async_current_entries()]
            matches = [
                info for info in async_discovered_service_info(self.hass)
                if candidate(info) and not any(
                    entry.get("camera_ip") == info.ip or entry.get("camera_mac") == info.macaddress
                    for entry in configured
                )
            ]
            if len(matches) == 1:
                self._suggestion = matches[0]
            elif matches:
                self._candidate_ips = sorted({info.ip for info in matches})
        if user_input is not None:
            try:
                settings = await with_lan_address(self.hass, user_input)
                self._phone = settings.pop("motion_phone", "off")
                if self._phone != "off":
                    settings["keep_status"] = True
                if self._suggestion and settings["camera_ip"] == self._suggestion.ip:
                    settings["camera_mac"] = self._suggestion.macaddress
                    settings["auto_bind"] = not user_input.get("bind_ip", "").strip()
                if self._pair_session is not None:
                    settings["email"] = self._pair_email
                self._choices = await self.hass.async_add_executor_job(
                    owner_choices, settings, self._pair_session)
            except InvalidAddress as err:
                field, reason = err.args
                errors[field] = reason
            except Exception:
                # Vendor errors can contain the full account response.
                errors["base"] = "owner_setup_failed"
            else:
                if self._choices:
                    self._pair_session = None
                    self._keep_status = settings.get("keep_status", False)
                    return await self.async_step_camera()
                errors["base"] = "no_cameras"
        address_field = str
        if self._candidate_ips:
            address_field = selector.SelectSelector(selector.SelectSelectorConfig(
                options=self._candidate_ips, custom_value=True,
                mode=selector.SelectSelectorMode.DROPDOWN,
            ))
        schema = vol.Schema({
            vol.Optional("keep_status", default=False): bool,
            vol.Optional("motion_phone", default="off"): vol.In(phone_choices(self.hass)),
            vol.Required("email"): str,
            vol.Required("password"): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)),
            vol.Optional("bind_ip"): str,
            vol.Required("camera_ip"): address_field,
        })
        suggested = {"camera_ip": self._suggestion.ip} if self._suggestion else {}
        if user_input:
            suggested.update({key: user_input[key] for key in ("camera_ip", "bind_ip", "keep_status", "motion_phone")
                              if key in user_input})
        step = "owner"
        if self._pair_session is not None:
            step = "network"
            schema = vol.Schema({k: v for k, v in schema.schema.items() if str(k) not in ("email", "password")})
        schema = self.add_suggested_values_to_schema(schema, suggested)
        return self.async_show_form(step_id=step, errors=errors, data_schema=schema)

    async def async_step_video_only(self, user_input=None):
        if user_input is None:
            return self.async_show_form(step_id="video_only", data_schema=vol.Schema({}))
        self._keep_status = False
        self._phone = "off"
        return await self.async_step_camera({"camera": next(iter(self._choices))})

    async def async_step_camera(self, user_input=None):
        if user_input is not None:
            _, settings, config, session = self._choices[user_input["camera"]]
            if self._keep_status and session is None:
                self._choices = {user_input["camera"]: self._choices[user_input["camera"]]}
                return await self.async_step_video_only()
            self._choices.clear()
            if "camera_mac" in settings and any(
                entry.data.get("vendor_live", {}).get("camera_mac") == settings["camera_mac"]
                for entry in self._async_current_entries()
            ):
                return self.async_abort(reason="already_configured")
            options = {}
            if self._phone != "off" and session is not None:
                if push_in_use(self._async_current_entries(), session):
                    return self.async_abort(reason="push_in_use")
                options.update(motion_push=True, motion_phone=self._phone)
            return await self._create_live(settings, config, session, options)
        labels = {key: item[0] for key, item in self._choices.items()}
        return self.async_show_form(step_id="camera", data_schema=vol.Schema({
            vol.Required("camera"): vol.In(labels),
        }))


def owner_choices(form, setup_session=None):
    """Close the session before showing the list. Keep only usable profiles."""
    client = account(form["email"].strip(), form.get("password", ""))
    try:
        if setup_session is not None:
            client.session_data = setup_session
            client.BASE_URL = setup_session["apiServer"]
            client.OPENAPI_BASE_URL = setup_session["openapiServer"]
        elif not client.authenticate():
            raise ValueError
        choices = {}
        # Limit setup to owned cameras. Skip shared homes and enrichment.
        for device in client._get_owned_devices(enhance=False):
            try:
                serial = device["serial_number"]
                settings = dict(bind_ip=form["bind_ip"], camera_ip=form["camera_ip"],
                    identity=dict(serial_number=serial, device_id=device["device_id"],
                                  host_key=device["host_key"], owner_user_id=client.session_data["userID"]))
                if "camera_mac" in form:
                    settings.update(camera_mac=form["camera_mac"], auto_bind=form["auto_bind"])
                config = load_profile(settings)
            except (KeyError, TypeError, ValueError):
                continue
            key = str(len(choices) + 1)
            name = device.get("name") or "Camera"
            session = None
            if form.get("keep_status"):
                try:
                    session = camera_session(client, config, form["email"], device)
                except (KeyError, TypeError, ValueError):
                    pass
            choices[key] = (f"{name} · Serial ending {str(serial)[-4:]}", settings, config, session)
        return choices
    finally:
        client._session.close()
