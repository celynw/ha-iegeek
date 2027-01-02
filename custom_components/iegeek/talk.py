"""Offer an administrator-only WebRTC subscription for the Talk card."""

from homeassistant.components import websocket_api
from homeassistant.components.camera import get_camera_from_entity_id
from homeassistant.helpers import config_validation as cv
import voluptuous as vol


def register(hass):
    websocket_api.async_register_command(hass, offer)


@websocket_api.websocket_command({
    vol.Required("type"): "iegeek/talk",
    vol.Required("entity_id"): cv.entity_id,
    vol.Required("offer"): vol.All(str, vol.Length(max=65536)),
})
@websocket_api.require_admin
@websocket_api.async_response
async def offer(hass, connection, msg):
    from .direct import DirectCamera
    from .rtc import TalkViewer

    camera = get_camera_from_entity_id(hass, msg["entity_id"])
    key = msg["id"]
    if not isinstance(camera, DirectCamera) or camera._relay.talk is None:
        connection.send_error(key, "disabled", "Enable administrator push-to-talk in Configure.")
        return

    handle = object()

    def send(message):
        if handle in camera._viewers:
            connection.send_message(websocket_api.event_message(key, message.as_dict()))

    viewer = TalkViewer(camera._relay, send, lambda: camera._viewers.pop(handle, None))
    camera._viewers[handle] = viewer
    connection.subscriptions[key] = viewer.close
    connection.send_result(key)
    try:
        await viewer.offer(msg["offer"])
    except Exception:
        await viewer.close()
        connection.send_message(websocket_api.event_message(key, {"type": "error"}))
