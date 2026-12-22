# Changelog

We follow [Semantic Versioning](https://semver.org/). During initial development,
minor versions introduce features or breaking changes. Patch versions contain
backward-compatible fixes. Breaking changes will include upgrade instructions.

## 0.5.0

Home Assistant can suggest a possible ieGeek camera from DHCP and
prefill its IPv4 address. Verify the address in your router and select
the matching camera in your ieGeek Cam account. Confirmed suggestions
follow subsequent DHCP address changes for that MAC.

Discovery is experimental and depends on the camera hostname and network.
Manual setup remains available. Existing entries keep their fixed addresses.
Camera labels now show the name and serial suffix without a list number.

## 0.4.0

Add a paired ZS-GX3S with a GB ieGeek Cam owner account. Sign in once
and select the camera without creating a profile file. Home Assistant
selects its LAN address automatically, with a manual override.

Enter the camera IPv4 address from your router. Live video uses vendor
signaling and direct LAN media. Protect Home Assistant backups because
they contain the selected camera’s media key. Existing profile entries
still need their file. No migration or camera reset is required.

Experimental. Account lookup and controlled playback were tested separately.
End-to-end HA OS playback on ordinary home Wi-Fi remains unverified.

## 0.3.2

- Open the Wi-Fi live video form directly. New users no longer see the development service as a setup option.
- Keep existing service entries working and explain when a paired camera profile is still required.

## 0.3.1

- Explain which setup option provides live video and which requires an existing camera service.
- Show the profile file and internet requirements before setup. Highlight the specific file or address that needs correcting.

## 0.3.0

- Add experimental standalone live video using a private paired camera
  profile, vendor signaling and direct LAN media. No account login or
  factory pairing is included.
- Existing local service entries keep their configuration and features.

## 0.2.0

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
