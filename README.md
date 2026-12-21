# ieGeek Local

Unofficial Home Assistant integration for the ieGeek ZS-GX3S battery camera.
Development target: firmware `6.1.2.20250215`.

**Experimental preview.** Keep the camera paired. Choose an existing
local camera service for recorder and settings features, or a paired
camera profile for live video on the same LAN.

If you have only the camera and the phone app, keep the camera paired.
The integration cannot create a profile or manage a spare Wi-Fi adapter yet.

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
3. In **Settings → Devices & services**, add **ieGeek Local**. Choose
   **Watch live video on my Wi-Fi**, enter the absolute profile path,
   the Home Assistant LAN IPv4 address and the camera LAN IPv4 address.
4. Open **ieGeek live** to request video. Setup checks the local profile
   only. Standalone playback has been tested in a controlled Core setup.
   Ordinary home-router startup and HA OS deployment remain unverified.

The bundled media engine includes patched CloudPlus code under its
[MIT notice](custom_components/iegeek/runtime/CloudPlus-LICENSE).

See the [changelog](https://github.com/celynw/ha-iegeek/blob/main/CHANGELOG.md)
for changes and upgrade notes.

## What works with a compatible backend

- Read camera availability, battery, signal and wake reports.
- Browse saved snapshots and event clips, including PIR history.
- With the media producer, start live view, capture snapshots, browse SD
  recordings, request night vision and adjust detection preferences.
- Configure local recording preferences and draw a Human Alarm Area.

A PIR report is a motion event. The integration does not infer that a person
is present. Some controls show a request or acknowledgment because camera
readback is unreliable. Battery cameras can take time to wake. Live view,
SD playback and active setting requests share a single media session.

## Installation for existing backend operators

Use Linux and Home Assistant Core 2026.10.4 or newer. The test suite uses
Python 3.14. Use a trusted backend operated on the same host, one data
directory per camera. The Home Assistant process must have permission to
connect to the backend's `camera_local_control.sock` and read its
`snapshots/` and `recordings/` directories. Preference changes need write
access to the data directory. Do not expose the socket on the network.

1. Copy `custom_components/iegeek/` into the Home Assistant configuration
   folder under `custom_components/`. The backend client is bundled.
2. For optional active controls, set `IEGEEK_BACKEND_ROOT` in the Home
   Assistant service environment to an absolute, trusted installation
   directory containing `.venv/bin/python`, `run_local_stream_probe.py` and
   the corresponding `private/` data directory. Install FFmpeg. Only point
   this at software you trust to run as the Home Assistant user. Leaving
   it unset disables the media launcher.
3. Restart Home Assistant. In **Settings → Devices & services**, add
   **ieGeek Local**. Choose **Connect to my existing ieGeek camera service** and enter the absolute data directory containing the
   socket. With the optional launcher this is the installation's
   `private/` directory.

The component does not provision devices, supply credentials or configure
network routes. An existing backend can use local daily operation. Pairing
and recovery may still require vendor access. The optional firmware query
explicitly runs the backend's `check_firmware.py` and contacts the vendor.
No firmware is installed.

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
