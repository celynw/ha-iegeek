# ieGeek Local

Unofficial Home Assistant integration for the ieGeek ZS-GX3S battery camera.
Development target: firmware `6.1.2.20250215`.

**Experimental live video on existing Wi-Fi.** Start with a camera
already paired to your ieGeek account. No separate camera service or
extra hardware is required. This preview still needs a private camera
profile file. If you only have the phone app, keep your camera paired
and wait for account setup. Do not reset it.

A second route using a dedicated Wi-Fi adapter is under investigation.
The integration cannot create a camera network or pair a new camera
offline. Offline daily operation after pairing and fully offline setup
are separate goals.

## Standalone live video on Home Assistant OS

This path requires an already paired GB camera on the EU service, FFmpeg,
and a private profile from the owner account. The profile is an advanced
prerequisite. This build cannot retrieve it or pair a factory-reset camera.
The camera and Home Assistant need internet access for vendor signaling
and a temporary TURN allocation. The media client restricts its UDP traffic
to the camera LAN address. Leave stream preload off to conserve battery.

1. Reserve both LAN addresses. Allow direct UDP between the camera and
   Home Assistant. Install the component and restart Home Assistant.
2. Place the profile JSON outside the web directory and component tree,
   for example at `/config/iegeek/device_info.json`. It needs the fields
   `serial_number`, `device_id`, `owner_user_id` and `host_key`. Keep it
   private, including backups. Pairing again can change the key.
3. In **Settings → Devices & services**, add **ieGeek Local**. Enter the absolute profile path,
   the Home Assistant LAN IPv4 address and the camera LAN IPv4 address.
4. Open **ieGeek live** to request video. Setup checks the local profile
   only. Standalone playback has been tested in a controlled Core setup.
   Ordinary home-router startup and HA OS deployment remain unverified.

The bundled media engine includes patched CloudPlus code under its
[MIT notice](custom_components/iegeek/runtime/CloudPlus-LICENSE).

See the [changelog](https://github.com/celynw/ha-iegeek/blob/main/CHANGELOG.md)
for changes and upgrade notes.

## Existing development installations

The separate local service is a development tool. Existing service
entries continue to work, including their recorder and settings features.
New installations open the live video form directly. The following
dashboard and notification features apply only to development entries.

## Optional dashboard and alerts

Add `/iegeek/human-area.js` as a JavaScript module under dashboard resources,
refresh the browser and add a manual card. Substitute your saved snapshot
camera entity ID in this example.

```yaml
type: custom:iegeek-human-area
entity: camera.iegeek_saved_snapshot
```

Use a recent image. Save replaces all areas with one eight-point polygon.
Clear removes all areas. The displayed acknowledgment is cached locally.
For actions, target the same camera with `iegeek.set_human_area` (16 alternating
x and y percentages, measured from the top left) or `iegeek.clear_human_area`.

Copy the optional [PIR notification blueprint](blueprints/automation/iegeek/pir.yaml)
into the corresponding folder under your Home Assistant configuration.
Select a wake or live motion event and the last NAS clip from the same camera.
Delivery to a phone depends on your chosen notification service.

## Development

Use a clean Python 3.14 virtual environment with FFmpeg and the TurboJPEG
shared library. From this repository's root run the following commands.

```sh
python -m pip install -r tests/requirements.txt
python -m pytest --asyncio-mode=auto tests
```

The tests use synthetic data and local sockets. They require no camera or
vendor login. Keep configuration files, credentials and real media outside
the checkout. Redact identifiers and paths from any diagnostic reports.

This project is independent of ieGeek and Home Assistant. It includes no
vendor APK, firmware, account login client or vendor artwork.
