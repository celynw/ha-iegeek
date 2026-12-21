# Changelog

We follow [Semantic Versioning](https://semver.org/). During initial development,
minor versions introduce features or breaking changes. Patch versions contain
backward-compatible fixes. Breaking changes will include upgrade instructions.

## 0.3.0 (unreleased)

- Add experimental standalone live video using a private paired camera
  profile, vendor signaling and direct LAN media. No account login or
  factory pairing is included.
- Existing local service entries keep their configuration and features.

## 0.2.0 (development snapshot)

This developer preview requires an existing local camera service. Fresh
Home Assistant OS installations cannot connect directly to a camera yet.

- Setup now explains which folder the camera service provides and what to
  check when Home Assistant cannot connect.
- Added **Requested general motion detection**, disabled by default. With a
  compatible service, enable the entity to save a request without changing
  PIR sensitivity. The displayed value is the request, not camera readback.
- Declared config entry setup explicitly for Home Assistant validation.

Existing users can keep their configuration. Older services continue to
offer their previous controls.

## 0.1.0 (initial development snapshot)

- Added camera status, wake history, saved media and optional live video.
- Added local recording preferences, night vision requests, detection
  preferences and the Human Alarm Area editor.
