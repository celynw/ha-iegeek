# ieGeek Local

Unofficial Home Assistant integration for the ieGeek ZS-GX3S battery camera.
Development target: firmware `6.1.2.20250215`.

**Developer preview.** This repository contains the Home Assistant client
for an existing local camera backend. It does not include the camera router,
pairing tools, recorder or media producer. There is no standalone installation
for a new camera yet. Keep an existing camera paired.

## Can I use this on Home Assistant OS?

If you have a camera and a fresh Home Assistant OS installation, **stop here**.
Installing this integration through HACS gives you the client only. There is
no service folder to select until a compatible camera service is running.
Creating a folder, entering the camera IP or resetting the camera will not
complete setup.

An existing installation can operate locally with camera internet access
blocked. Initial pairing without the vendor has not been demonstrated.
The camera must also be routed to the local service. Sharing a Wi-Fi network
with Home Assistant alone does not establish that route.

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
   **ieGeek Local**. Enter the absolute data directory containing the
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
vendor APK, firmware, bundled cloud client or vendor artwork.
