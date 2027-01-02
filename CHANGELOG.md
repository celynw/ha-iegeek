# Changelog

We follow [Semantic Versioning](https://semver.org/). During initial development,
minor versions introduce features or breaking changes. Patch versions contain
backward-compatible fixes. Breaking changes will include upgrade instructions.

## 0.36.0

- Listen and speak on the same Talk card. Listening pauses while you speak.
- Optionally boost quiet speech sent to the camera speaker.
- Restart the two-minute card timeout when using Talk or Listen.
- Refresh the dashboard after updating. If your card is cached, change
  the module resource URL to `/iegeek/talk.js?v=0.36.0`.

## 0.35.0

- Add an opt-in administrator Talk card with live video and hold-to-speak audio.
- Optionally listen to live WebRTC audio and view vendor reports for the microphone, speaker and recording audio.
- Limit built-in phone alerts without dropping reports from the calendar.
- Choose among multiple DHCP candidates during owner setup or enter a fixed address.

## 0.34.1

- Reuse the SD lookup connection for a matching motion picture from a
  recording up to 20 seconds long. If playback fails, retry on a separate
  connection. The initial text alert and 20-second wait are unchanged.

## 0.34.0

- Choose a Companion App phone during account setup or in Configure.
  Motion alerts can include a matching SD picture without importing a
  blueprint. Existing installations keep their current behavior.

## 0.33.0

- Add Load motion image for a retained vendor report and optional
  picture follow-up actions to the motion blueprint. Existing alerts
  remain text-only until an image is selected.

## 0.32.0

- Choose a later frame or a labelled sequence in Load SD recording image.
  Existing calls still show the first frame. Changing the selection
  reuses the cached clip while available.

## 0.31.0

- Select an SD recording to show its first frame in a separate image
  entity. Load SD recording image defaults to cached video only. Allow
  a full clip download explicitly to fetch an uncached recording.

## 0.30.0

- Add read-only motion detection, PIR detection and PIR sensitivity
  sensors to vendor status. They share the existing refresh and work
  with camera setting requests disabled.

## 0.29.0

- In Media, show SD clips that cover a motion report's receipt time
  before clips that only start nearby. Flag gaps while keeping the day's
  other clips available. This uses the existing listing and adds no wake.

## 0.28.0

- Add optional motion report times to List SD recordings. Combine with
  Cache only to compare saved reports and clips without waking the camera.
  The comparison assumes matching clocks and does not prove causation.

## 0.27.0

- Show saved camera profile choices in standalone diagnostics even when
  setting requests are disabled. Downloading diagnostics makes no network
  requests and leaves camera settings unchanged.

## 0.26.0

- Add opt-in vendor image rotation, status indicator and anti-flicker
  controls where advertised. Use Refresh camera capabilities once in
  Configure to discover supported settings with a saved owner session.

## 0.25.0

- Add opt-in vendor requests for the sound and light alarm, method,
  built-in tone, volume, duration and flashing lights where supported.
  Enabling the alarm can trigger loud sound
  or flashing light on motion. Existing sessions need a fresh owner
  sign-in to discover support.

## 0.24.0

- Request a camera alarm interval with vendor controls enabled. Choices
  follow the camera profile. Existing sessions need a fresh owner sign-in
  to discover support. This setting is independent of the alert blueprint.

## 0.23.0

- Add opt-in vendor alarm work mode requests for cameras advertising the
  three-mode profile. Existing sessions need a fresh owner sign-in to
  discover support. Changing mode may affect recording and detection.

## 0.22.0

- List SD playback clips by camera date from Home Assistant actions and
  automations. Results include durations and media IDs and share the
  Media browser cache. Cache-only queries never wake the camera.

## 0.21.0

- Optionally limit repeated vendor motion alerts. Re-import the vendor
  motion blueprint to choose a minimum interval. The default remains zero.

## 0.20.0

- Offer three night-vision request buttons with vendor setting controls
  enabled. Full Color can turn on the camera light. No mode readback.
- Offer a Home Assistant repair when the vendor explicitly rejects a
  saved session. Keep media available while waiting for the owner.

## 0.19.0

- Enable the Human Alarm Area card and actions on standalone cameras
  with vendor setting requests enabled. The vendor can accept a request
  without confirming camera state or a change in detection.

## 0.18.0

- Add experimental QR setup for an unpaired ZS-GX3S with a GB owner
  account and internet access. Physical scanning from Home Assistant
  remains unverified. Already paired cameras should stay paired.

## 0.17.0

- Open a motion report in Media to browse the day’s SD clips by start
  time proximity. Use the Home Assistant time zone for current-day caching.
- Browse cached SD recordings directly, including during live view.
  Expired selections in this folder never wake the camera.
- Include SD free space when vendor status reports usable capacities.

## 0.16.0

- Optionally enable vendor status with the initial setup login. Session
  storage stays off by default. Existing entries keep their settings.
- Group standalone camera entities on one Home Assistant device per entry.
- Update local addresses from Reconfigure while keeping the camera identity,
  options and history. Changing the camera IP stops DHCP tracking for that entry.

## 0.15.0

- Keep up to 500 vendor motion reports across restarts and reloads.
  Remove the camera entry to delete its saved calendar.
- Add a standalone notification blueprint with optional conditions and
  your choice of notification action. Import it separately from GitHub.

## 0.14.0

- Show the latest 500 vendor motion reports in Home Assistant Calendar
  when vendor motion events are enabled. History clears on reload or restart.

## 0.13.2

Selecting an uncached SD recording during live view now tells the Home
Assistant media browser why it cannot play and when to retry. Cached
recordings and downloads already in progress remain available.

## 0.13.1

Replaying or seeking in an SD recording keeps it among the four most
recently used clips. Browsing older months now reuses a fresh scan when
all recorded days are already indexed. This can avoid extra camera
sessions without increasing the cache size or extending expiry times.

## 0.13.0

Download diagnostics from the integration entry to check video, SD activity
and vendor connection status without waking the camera. The integration
now saves renewed platform and device credentials after successful status
reads. An expired owner session can still require sign-in.

Unchanged vendor readings, settings and video diagnostics no longer report
again on unrelated updates. Use **Last vendor refresh** to track successful
reads. Configure now flags notifications enabled without motion events.

## 0.12.4

Reopening an SD recording while the previous request closes now waits for
cleanup and starts a fresh read. Simultaneous viewers share that read.
Vendor status now distinguishes a rejected owner session from a temporary
refresh failure. Reconnect in Configure if you see `reconnect_required`.

## 0.12.3

Motion notifications now retry when the vendor listener fails to start.
After three retries, use **Refresh vendor status** to try again without
restarting Home Assistant. Reports during an outage can still be missed.

## 0.12.2

Live view now retries after 14 seconds without video once playback has
started. Previously a stalled direct session could wait 40 seconds and
outlast Home Assistant's HLS stream. This reduces the risk of a frozen
viewer. Camera wake and reconnection can still interrupt playback.

## 0.12.1

With the optional vendor connection enabled, battery and other status
readings now refresh after motion reports or video starts when the last
attempt is at least an hour old. Automatic reads use the vendor cache.
Quiet cameras are not polled. **Refresh vendor status** still works on demand.

## 0.12.0

**Automatic live playback** lets Home Assistant use HLS over its existing
connection when WebRTC cannot reach the viewer. Both players start together
and share a camera session. Home Assistant prefers WebRTC once it plays.

Existing HLS selections stay on HLS. Other installations default to
Automatic. Choose **Configure → Live playback → WebRTC only** to keep the
previous startup behavior and avoid HLS buffering and extra idle time.

## 0.11.0

**ieGeek live** now shows a cached preview. Open live view or press
**Refresh snapshot** to populate it. Dashboard stills and
`camera.snapshot` never wake the camera. Before the first image they
return a “No snapshot yet” graphic. Refresh before saving a new photo.

An unanswered live start gets one earlier retry if no video has arrived.

## 0.10.0

The SD browser checks the latest 12 months and shows only months the
camera reports as recorded. Use **Check SD year** for older footage.
The calendar now starts with a nonzero request number to avoid a
five-second retry observed on the ZS-GX3S.

Selecting a clip returns its playback address immediately. The player
requests the recording at that address, so a slow earlier selection
cannot return a different clip at the new address.

## 0.9.0

Open a month to fetch the recording lists for its marked days in the
same camera session. This loads timestamps and durations only. If the
camera is slow, remaining days load when selected. Past day listings
stay in memory for up to 30 minutes.

## 0.8.2

Media uses a simple play symbol and a shorter **SD card** label for
one camera. Month views show recorded days only. Use **Older dates**
to check a different month.

Repeated requests share a download. Browsing a recording's details
no longer queries the camera. Calendar results are cached for one minute.

## 0.8.1

Show a local camera icon in Media and label month links with their
destinations. SD playback retries once if a session ends without a
matching reply. Camera rejections now show the response code.

## 0.8.0

Browse and play camera SD recordings under **Media → ieGeek recordings**
on existing Wi-Fi. Close live view first. Calendar and playback requests
use vendor signaling and direct LAN data. No optional account connection
is required. Playback is video only and takes time to prepare.

The **First video frame** diagnostic is disabled by default for new
entities. Existing entity preferences are preserved.

## 0.7.1

Live view renews the camera session 109 seconds after the first decodable
frame to reduce interruptions at the two-minute cutoff. The viewer stays
open. Expect a pause while the camera starts the next stream.

## 0.7.0

Optional vendor features are off by default. In **Configure**, enable
camera status to see battery, charging, Wi-Fi and SD information. Choose
motion events, panel alerts and setting requests separately.

Enabling this connection stores your email, session and device token in
Home Assistant and backups. Your password is discarded. Signing in may
log the phone app out. Live video continues without this extra session.

Verified status reads on a GB account. Motion and settings were tested
with fixtures only. Vendor readback does not prove camera persistence.

## 0.6.0

Live view now defaults to native WebRTC. Compressed H.264 goes to the
viewer without server-side decoding, re-encoding or an FFmpeg subprocess.
The integration keeps the viewer connected across camera session renewals,
drops stale queued frames and resumes at a fresh keyframe. Brief pauses
can still occur. New diagnostics report connection state, retries and
time to first frame.

If playback fails, choose **Configure → Use HLS instead of WebRTC**.
WebRTC needs a compatible H.264 decoder and UDP connectivity to Home
Assistant. Verified with saved camera video on local WebRTC peers and
simulated interruptions. Live browser latency and recovery on HA OS have
not yet been measured.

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
