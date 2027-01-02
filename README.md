# ieGeek Local

Unofficial Home Assistant integration for the ieGeek ZS-GX3S battery camera.
Development target: firmware `6.1.2.20250215`.

**Experimental live video and SD playback on existing Wi-Fi.** No separate
camera service or extra hardware is required. If your camera is already
paired, keep it paired and follow the standalone instructions. Do not
reset it. For an unpaired camera, see [QR setup](#experimental-qr-setup).

A second route using a dedicated Wi-Fi adapter is under investigation.
The integration cannot create a camera network or pair a new camera
offline. Offline daily operation after pairing and fully offline setup
are separate goals.

## Standalone live video on Home Assistant OS

Use a GB owner account on the EU service and a paired ZS-GX3S.
The camera and Home Assistant need internet access for vendor signaling
and a temporary TURN allocation. Video travels directly over the LAN.
Leave stream preload off to conserve battery.

1. Install the integration, restart Home Assistant and allow direct UDP
   between Home Assistant and the camera.
2. In **Settings → Devices & services**, open a discovered camera, or add
   **ieGeek Local** manually and choose **Sign in to ieGeek Cam**.
3. Check the suggested camera IPv4 address against your router or enter
   it manually. Enter your ieGeek Cam email and password. Leave the
   Home Assistant address blank for automatic selection. To read battery,
   Wi-Fi and SD status, optionally choose **Keep the session for vendor
   camera status**. For motion alerts, choose a phone under **Phone motion
   alerts**. This also keeps the session. Signing in can sign the phone app out.
4. Select the camera by name and serial suffix. Other models may appear.
   Open **ieGeek live** to test playback. Setup does not verify reachability.

Discovery uses DHCP reports seen by Home Assistant. A matching radio
prefix and nine-digit hostname suggest a possible camera. They cannot
identify the account device. Some cameras advertise only a generic name
and need manual setup. Accepting the suggested address links the camera
to that MAC so later DHCP reports can update its address. Changing the
suggestion or setting up without one keeps the address fixed. When several
candidates appear, choose an address from the list or type another one.
Both choices keep the address fixed. Reserve
fixed addresses in the router. Existing entries keep their original settings.

### Experimental QR setup

Use this only with an unpaired ZS-GX3S already waiting for a QR code.
This path needs a GB ieGeek owner account, vendor access, and a 2.4 GHz
network with internet access. No phone app is required by the flow.
Signing in can sign the app out. A scan can bind the camera to the
account and change its media key. Cancelling cannot reverse a scan.

1. Add **ieGeek Local** manually and select **Pair a new camera by QR code**.
   Sign in to request an owner setup token. Use a trusted connection and
   keep the screen private.
2. Enter the Wi-Fi name and password. Home Assistant sends these to your
   browser to draw the code. The integration excludes them from the
   vendor request and saved entry. The QR itself contains both credentials
   and a setup token. Do not share screenshots or debug logs.
3. Show the screen to the camera. Use a light theme for a dark code on
   a light background. Continue once the camera shows a steady blue light.
4. Confirm the IP address in your router. Select the correct camera from
   the refreshed account list and test live video. If the session expired
   after pairing, use **Sign in to ieGeek Cam** to finish setup.

The Home Assistant setup flow has been exercised with simulated responses. A
separate lab tool paired a previously owned camera using the same payload
format. Physical scanning from Home Assistant and first-time binding on
a factory-new camera still need verification.

### Change a local address

In **Settings → Devices & services → ieGeek Local**, open the camera entry
menu and choose **Reconfigure**. Enter the camera address shown by your
router. Leave the Home Assistant address blank to select the interface
for that address. A change reloads the entry and interrupts playback.
It preserves the pairing, entity IDs and saved history. If vendor status
is enabled, reloading also reconnects that service.

Changing the camera IP manually stops tracking the previously discovered
MAC. Reserve the new address in your router. Changing only the Home
Assistant address keeps an existing DHCP association.

### Push-to-talk

An administrator can use the optional Talk card over HTTPS or localhost.
The card needs a browser with microphone access and a direct WebRTC
connection to Home Assistant. It works independently of the live player
selection. The card starts muted. With **Include camera audio in WebRTC**
enabled, select **Listen** to hear the camera on this same video feed.
Listening pauses while you hold the button and resumes on release.
Select **Mute** to turn listening off. **Boost my voice** makes quiet
speech louder at the camera speaker without changing camera settings.

1. Open **Configure** for the camera and enable **Allow administrator push-to-talk**.
2. Under **Settings → Dashboards → Resources**, add `/iegeek/talk.js` as a JavaScript module. The Resources menu may require Advanced mode.
3. Add a Manual card using your own camera entity.

```yaml
type: custom:iegeek-talk
entity: camera.iegeek_live
```

Select **Connect** to open live video. This can wake the camera using vendor
signaling. The video and outgoing voice travel over the LAN on the same
camera connection. Hold **Hold to talk**, allow microphone access, and
wait for **Speak now**. If the permission prompt interrupts the hold,
press again. Release to stop. Each hold lasts up to 30 seconds. Only
one speaker can talk at a time. **Disconnect** closes the card's stream.
It also disconnects when hidden or after two minutes without a Talk or Listen action.

The card sends your browser microphone audio to the camera speaker.
It does not change microphone, recording or alarm settings on the camera.
Speaker playback was verified with a test signal. Browser voice delivery
was tested with a simulated camera. Speech clarity is unverified.

### Account and profile data

Setup uses pycloudedge to read the owner's devices. The integration saves
the selected camera identifiers, media key and addresses in Home Assistant.
Protect your configuration and backups. By default the password and account session
are discarded. Pairing again can change the key.

Existing profile entries keep working and still need their file.
For manual setup, choose **Use an existing profile file** and supply
the absolute path to a private JSON file outside the web and component
directories with `serial_number`, `device_id`, `owner_user_id` and `host_key`.

Owner lookup and controlled Core playback have been verified separately.
Live and SD playback have also been reported working on home Wi-Fi.

The bundled media engine includes patched CloudPlus code under its
[MIT notice](custom_components/iegeek/runtime/CloudPlus-LICENSE).

See the [changelog](https://github.com/celynw/ha-iegeek/blob/main/CHANGELOG.md)
for changes and upgrade notes.

## Playback and recovery

In **Configure → Live playback**, **Automatic** lets Home Assistant start
HLS and WebRTC together. The standard viewer switches to WebRTC when it
receives video. If a remote viewer cannot establish a direct UDP path,
HLS can continue over the authenticated Home Assistant connection.
Both players share one active camera session. No new relay service or
inbound port is required for HLS.

- **Include camera audio in WebRTC** is off by default. Enabling it shares
  incoming sound with viewers who have access to this camera and support
  PCMU. Unmute the player to listen. The existing video connection carries
  the audio. HLS and SD playback remain video only. This option does not
  enable the camera microphone, send your voice or change SD recording.
- **WebRTC only** forwards compressed H.264 directly to the viewer. Choose
  this on a working LAN to avoid starting FFmpeg and minimize battery use.
- **HLS only** skips WebRTC negotiation. Existing HLS selections are kept.
  HLS uses FFmpeg to repackage video without re-encoding. It adds buffering
  and can keep the camera awake while Home Assistant expires idle streams,
  including after Automatic switches to WebRTC. In Core 2026.10.4 fixtures
  without preloading, the HLS session closed about 30 seconds after the
  last segment request. This measures the session, not physical sleep.

The camera still needs to wake and negotiate a session. Live view renews
the session 109 seconds after the first keyframe. If video stops arriving
for 14 seconds during playback, the integration reconnects early.
In one ZS-GX3S comparison the picture froze for about six
seconds during renewal and 19 seconds at the camera’s natural cutoff.
Recovery time varies with the camera and network.

The **First video frame** diagnostic is disabled by default for new
entities. Enable it in the entity settings to troubleshoot startup.
The video connection, retry count and time to first video frame sensors
describe the current or most recent viewing session. First frame measures
time at Home Assistant, excluding browser buffering. Multiple viewers
share one camera stream. Close all viewers to conserve battery.

## Snapshots and dashboard previews

Use **ieGeek live** in a Picture Entity card with camera view set to
**Auto**. A still preview reads the last available image without starting
a camera session. Selecting **Live** or preloading a stream keeps the
camera awake. Before the first image, the preview says “No snapshot yet”.

Press **ieGeek Refresh snapshot** for a new still. From standby this
opens a short live session using vendor signaling and LAN video. It
closes after the first keyframe. During live view the button reuses a
keyframe up to two seconds old or waits for the next one. If the SD
card is busy, let the recording load first.

For an automation, run **Press** on the refresh button, then
**Take snapshot** on **ieGeek live** with a destination Home
Assistant can write to. Keep the actions in sequence. The camera action
alone saves the cached image, including the initial status graphic if
no frame has arrived. The camera attribute `snapshot_received_at` is
empty until a real frame arrives. Its timestamp comes from Home Assistant.

The integration keeps one compressed keyframe and its JPEG in memory.
Restarting or reloading clears both. Files explicitly saved by automations
are separate. The optional vendor status connection is unnecessary.

## SD recordings

Close all live viewers and open **Media → ieGeek recordings → SD card**
for your camera. Opening the card checks the current month and the
preceding 11 months in one connection, including across gaps. Only
months with recorded days appear. The scan allows up to five extra
seconds after the first reply. An incomplete scan can miss a month.

For older footage or to recheck a year, run **ieGeek Local → Check SD
year** in Home Assistant's Actions tool. Select the standalone camera,
enter a year and reopen the SD card. The action reports which months
have recordings and which could not be checked. Discovered months stay
listed until a check reports them empty or the integration reloads.

For automations, run **ieGeek Local → List SD recordings** with a
standalone camera and a date on the camera clock. Save the response
in a variable. Each camera entity ID maps to a result with `day`,
`total`, `clips` (newest first) and `next_offset`. Each clip includes
`start` in camera time without a time zone, `seconds` and a Home Assistant
`media_content_id` for video playback. Long recordings can span several
clips. Listing shares the Media browser cache and downloads no video.
It can wake the camera. Close live view before a new query.

Enable **Cache only** to avoid waking the camera. Check `total` before
using the list. A null total means the date is missing from the cache or
has expired. Zero means a successful query found no clips.

### Picture from an SD recording

Run **Load SD recording image** on the **ieGeek SD recording image**
entity. Paste the clip's `media_content_id` from **List SD recordings**.
**Cache only** defaults to on. Play the clip first or disable that option
to allow downloading the full clip, which may wake the camera and needs
vendor signaling. A cached list alone contains no video.

The default is the first frame. Set **Start within recording** to a time
in seconds to see a later frame. Turn on **Show a sequence** for up to six
pictures at one-second intervals from that point. Labels and the
`frame_offsets` attribute show actual video times relative to the clip
start. Each selection uses the first available frame at or after its
target. Near the end there may be fewer pictures or no frame available.
These times cannot establish which movement triggered a recording.
It stays in memory until another selection succeeds or the integration
reloads. Check `recording_start` (camera time) and `recording_seconds`
to identify it. A failed selection leaves the previous image in place.
Reading the image never starts live view or contacts the camera.
Home Assistant users with image access can see the selected picture.

### Motion reports and paging

Enable **Include motion reports** to add `motion_reports` to each clip.
Each entry has a UTC `received` time, `type` and `sequence`. This uses the
same local history as the motion calendar, with no extra camera request.
A null value means the listener is disabled. An empty list means no
retained report fell within the clip. Receipt time in Home Assistant's
time zone must fall at or after the camera start and before the end.
Clock differences, repeated daylight-saving hours and delayed reports
can produce misleading matches. A report does not identify the cause
of a recording. Leave this option off for the original response.

The default page contains up to 50 clips. Set `limit` from 1 to 100 and
pass `next_offset` as `offset` until it is null. An empty day returns an
empty list. New recordings can shift pages after the cache expires.

Calendar queries can wake the camera. They load timestamps and durations
in camera time. Days missing from the index load on demand. Calendar
and current-day results are cached for one minute, earlier days for up
to 30 minutes. The camera may overwrite footage before a refresh.

With vendor motion events enabled, **Find SD recordings by motion
report** appears in **ieGeek recordings** after the first report. The
report list is local. Choosing one can wake the camera to read that
day directly, skipping the month scan. Clips that span the receipt time appear
first, labelled **Includes report time**. The remaining clips follow
in order of nearest start time. If none cover the report time, the
folder says so and keeps the rest of the day available. Home Assistant uses its own time zone for reports
and the camera’s clock for clips. A delayed report or clock difference
can put the relevant recording elsewhere. During the first hour after
midnight you can also check the previous day.

Playback is video only. Each selection has its own authenticated URL.
When the player requests it, Home Assistant downloads the selected interval
before playback, so longer recordings take longer to start. Intervals
are split into clips of up to two minutes. Up to four prepared MP4s
are cached in a temporary directory until eviction or integration unload.
Opening a fifth clip evicts the least recently used one.
After playing a clip, reopen **Media → ieGeek recordings** and choose
**Cached SD recordings** for the most recently played copies, including
during live view. This folder only appears while copies are available.
An expired selection here never downloads a recording again. Replaying or
seeking in a cached clip does not start another camera session.
Live view and new SD downloads share one camera connection. While live
view is active, Home Assistant can replay cached recordings. For a new
recording, close live view on all devices and wait for **Video connection**
to show **idle**. HLS can take about 30 seconds to release the stream.
If a player already has a URL, it may show a generic media error.
Select the recording again from Media once the connection is idle.

## What goes through ieGeek

On existing Wi-Fi, starting or renewing live view and opening an SD
session require vendor services. Session negotiation includes client,
camera and session identifiers, local IP and port information and a
media offer. The vendor can observe the public address and timing.
Home Assistant requests a temporary TURN allocation but sends media
traffic only to the configured camera IP. There is no cloud video fallback.
The SD calendar and recording selection travel over the direct connection.
This describes the integration. The camera may independently communicate
with vendor services according to its own configuration.

## Optional vendor connection

If you kept the session during setup, status is already enabled. Choosing a phone during setup enables motion
events too. Setting requests stay off until you enable them in **Configure**.
If the service did not return a usable camera token, setup offers to
continue with video and SD playback only.

To add status later, open **Configure** and turn on **Connect to ieGeek
for camera status**. Enter your UK owner login. This can sign the phone
app out. Home Assistant saves the email, vendor session and device token
in its configuration and backups. Successful status reads save renewed
platform credentials and the selected camera’s updated token. The password
is discarded. Leave both login fields blank to keep your session. To renew
an expired session, enter the login again. Turn the connection off to
remove the session from the entry. This does not erase earlier backups.

After upgrading, open **Configure**, leave the login fields blank and
select **Refresh camera capabilities once** to discover newly supported
controls using your saved session. Keep vendor status enabled. This reads
the owner's device list from ieGeek, matches the paired camera and stores
only its supported settings flags from that response. A change reloads
the camera and can interrupt playback. The option resets after use.
An expired session still needs sign-in. No camera settings are sent.

- **Microphone**, **Speaker** and **Recording audio** show the last vendor
  settings report. Missing or unsupported values show as unknown. Use
  **Last vendor refresh** to check its age. These readings do not establish
  that sound is audible or that a clip contains audio.
- **Motion detection**, **PIR detection** and **PIR sensitivity** show
  the last vendor report even with setting requests disabled. Check
  **Last vendor refresh** for its age. The switches reported by the
  vendor can differ from each other and from the camera's local state.
  Sensitivity runs from 1 to 10. Missing or unsupported values show as
  unknown. These readings cannot confirm a trigger or an SD recording.
- Battery, charging, Wi-Fi strength and SD status come from the vendor's
  last reported values. **SD card free** shows a percentage only when a
  healthy card reports comparable total and remaining capacities. Its
  attributes show both original values. The service may omit them. Home Assistant reads them at setup and again
  ten seconds after a motion report or the start of video if the last
  attempt was at least an hour ago. Reports in a burst share one read.
  This uses the vendor server and sends no camera wake command. During
  quiet periods the values can stay unchanged. **Refresh vendor status**
  bypasses the hour limit. **Last vendor refresh** shows retrieval time,
  which can be later than the camera measurement. Use this timestamp for
  freshness. Unchanged sensors and settings no longer report again on
  each read or motion connection change.
  If **Vendor status** shows `reconnect_required`, the vendor rejected the
  saved session. Open **Settings → Repairs** and sign in with the same
  owner account, or reconnect in **Configure**. Video and SD access remain
  available while the repair is pending. Saving credentials reloads the
  camera and interrupts playback. A successful manual status refresh
  clears a stale prompt. You can also disable vendor status in Configure.
  For `refresh_failed`, check connectivity and try **Refresh vendor status**.
- **Receive vendor motion events** keeps an encrypted MQTT connection open
  for PIR and motion reports. Choose phone or panel alerts, or use
  the motion event entity in an automation. Use only one push listener
  per account. Reports can be missed while disconnected.
  The **ieGeek motion history (vendor)** calendar shows the last 500
  reports saved locally for this camera. Each one-second marker shows
  when Home Assistant received a PIR or motion report. Repeats may refer
  to the same movement. A marker does not confirm a recording. Browsing
  uses memory only. Home Assistant saves times, types and sequence numbers
  locally in batches of five seconds. An abrupt shutdown can lose recent
  reports. Disabling the listener hides this history. Removing the entry
  deletes its saved calendar, though backups and Recorder can retain data.
  If the listener fails to start, the integration retries after 30 seconds,
  then two minutes, then ten minutes. A successful manual vendor status
  refresh also retries startup. Once started, MQTT handles reconnects.
- **Allow camera setting requests** adds separate controls for PIR
  sensitivity, motion and human detection, and SD recording and length.
  Turning recording off can prevent new recordings. The controls show
  the vendor's reported settings. A successful request does not establish
  persistence or confirm recording on the card.
- **Image rotation**, **Status indicator** and **Anti-flicker** use
  camera capabilities from sign-in or a manual refresh.
  Anti-flicker offers only the advertised choices, such as 50 Hz and
  60 Hz. Rotation requests the camera setting and does not transform
  video in Home Assistant. The indicator request may leave the blue
  wake light unchanged. These controls display vendor reports. The image
  and LED effects have not been independently verified.
- **Sound and light alarm** requests On or Off for the camera alarm.
  **On can arm a loud siren or flashing light on motion.** Check the
  reported method and volume first. The supported profile also offers
  **Audio**, **Light** or **Both**, three built-in tones and a whole-number
  volume from 0 to 100. These are vendor requests. Each changes one setting
  and requests a status refresh. Selecting a tone, method or volume sends
  no master switch command. There is no preview or immediate siren button.
  Some profiles also advertise alarm duration. This is separate from SD
  recording length. **Keep on** may prolong sound or flashing. Physical output and
  persistence remain unverified.
- On supported cameras the **red and blue flashing alarm lights** buttons
  request On or Off separately from the alarm master. The app describes
  alternating flashes on detection. A press sends one vendor request
  without a status query. Button timestamps cannot confirm the light state.
- **Request Alarm interval (vendor)** offers the intervals advertised by
  the camera at sign-in or refresh.
  The tested profile advertises Off, 2 minutes, 5 minutes and 10 minutes.
  Off disables the interval. It does not send a request to disable PIR.
  Use Custom alarm work mode for manual settings. The displayed interval
  follows the vendor report. The effect on repeated alarms and recordings
  is unverified. To limit phone alerts alone, set **Minimum seconds between phone alerts** in Configure.
- **Request Alarm work mode (vendor)** appears with setting requests
  enabled when the owner login reports the supported three-mode profile.
  The app describes
  **Power Saving** as limiting clips to ten seconds, **Performance** as
  extending recording and using more battery, and **Custom** as allowing
  manual detection, duration and alarm interval choices. Changing modes
  may override recording and detection preferences. The selection follows
  vendor status. Actual recording and battery effects remain unverified.
  This control does not request continuous recording.
- With setting requests enabled, the camera device also has three
  night-vision buttons. **Request Intelligent Vision** can use white
  light on motion. **Request Full Color with night light** may keep a
  light on at night and use more battery. **Request Black and White**
  asks for monochrome night vision. Each press sends a vendor request.
  The button time records a press. It cannot confirm the active mode.
  The integration avoids querying the mode because reads can affect output.

The optional account session is independent of video playback. A GB
account received motion reports in Home Assistant. In an Android test, a PIR report
automatically triggered a text alert. The same notification then gained
an SD picture. Home Assistant prepared the image about 44 seconds after
receiving the report. The effect of vendor setting requests still
needs verification.

### Phone notifications

Choose **Phone motion alerts** during account setup. Pick a registered
Home Assistant Companion App device and either **Text** or **Text and SD
picture**. This saves the vendor session and enables motion events for
that camera. Leave **Off** to skip phone alerts. If no devices appear,
connect the Companion App to this Home Assistant instance first.

For an existing camera, open **Configure**, enable the vendor connection
and **Receive vendor motion events**, and select the phone there.
No blueprint or automation is required. By default each report sends text right
away. Picture mode waits 20 seconds before looking for a matching SD
recording. This can wake the camera. Downloading the full clip and
preparing the picture take extra time. For a fresh lookup and one matching
clip up to 20 seconds long, Home Assistant tries playback on the same
connection. If that fails, it can reconnect for playback.
If no single recording covers the report time, the text stays. The
phone retrieves the current shared image from Home Assistant, so a later
selection can change what it sees. Mobile push may use external services.

In **Configure**, set **Minimum seconds between phone alerts** to limit bursts.
The first report starts the timer for this camera. Later reports during that
time still reach the calendar, panel and automations, but skip phone delivery
and SD picture lookup. They do not extend the timer. A failed text service
call clears the timer. Reloading the integration or restarting Home Assistant
also clears it. Set zero for every report.

#### Optional automation for custom delivery

For schedules, a cooldown or custom actions, leave **Phone motion alerts**
off to avoid duplicate notifications and use the blueprint instead.

1. Enable **Receive vendor motion events**. Leave the built-in panel
   notification off if you only want phone alerts.
2. In **Settings → Automations & scenes → Blueprints**, import the
   [vendor motion blueprint](https://github.com/celynw/ha-iegeek/blob/main/blueprints/automation/iegeek/vendor_motion.yaml)
   using that link. Create an automation from it.
3. Select **ieGeek Motion (vendor)**. Optionally add schedule or presence
   conditions. Choose your phone notification action and use
   `{{ alert_message }}` for its message and `{{ alert_title }}` for its title.

By default the automation sends text immediately without fetching video.
For an optional follow-up, choose the same camera’s **SD recording image**
and set **Picture follow-up actions**. Selecting the image enables a
lookup after the initial actions finish (20 seconds by default), even if the follow-up
actions are empty. This can wake the camera and download a full clip via
vendor signaling and LAN playback. Use `{{ alert_image }}` for the image
entity ID in an action that accepts one. This shared picture can change
on the next selection. A phone may fetch it later.

**Load motion image** takes the motion event’s `sequence` and returns
`loaded` per image entity. It defaults to cache only. The blueprint permits
a fresh lookup if the cached date has no match. Only a single clip covering
the local receipt time on that date qualifies. The picture uses the frame
at or just after one second, or the start for a one-second clip. Missing,
delayed, overlapping or cross-midnight recordings can leave a report
unmatched. Failed lookups leave the earlier picture in place and skip
the follow-up. Re-import the blueprint to use the new options.

By default every eligible report can
send an alert. Set **Minimum time between alerts** in seconds to limit
repeats. The timer starts when this automation begins its actions, even
if delivery fails. Skipped reports do not extend it. PIR and motion share
one timer per automation. Existing users can re-import the blueprint to
get this option. Delivery depends on the notification service you select.

## Diagnostics

Open **Settings → Devices & services → ieGeek Local**, then choose
**Download diagnostics** from the camera entry menu. This reads existing
Home Assistant state without starting video or contacting ieGeek.

- **vendor.profile_choices** lists the dropdown options supported by the
  saved camera profile, even with setting requests disabled. These are
  choices, not current values. An older session can lack capability data.
  Use **Refresh camera capabilities once** to update it.
  **vendor.controls_enabled** shows whether setting requests are allowed.
- **video** shows playback mode, connection state, subscriptions, retries
  and first frame timing. One viewer can use two subscriptions during
  Automatic playback. An idle connection does not prove physical sleep.
- **sd** counts queued or active reads and cached clips.
- **vendor** shows status, last successful retrieval, motion connection
  and pending refresh or retry timers. It is empty when disabled.

The integration omits camera identifiers, addresses, account details,
recordings and credentials. Home Assistant adds system and integration
information. Review the file before sharing it.

## Human Alarm Area

The optional editor sends one eight-point polygon or clears **all**
areas. Saving replaces any areas already set in the app. It does not
add a person detector or change PIR reports into person alerts.

1. Enable **Allow camera setting requests through ieGeek** in Configure.
   Press **ieGeek Refresh snapshot** to obtain a current frame.
2. Add `/iegeek/human-area.js` as a JavaScript module under dashboard
   resources. Refresh the browser and add a manual card using the live
   camera entity for the device you want to configure.

```yaml
type: custom:iegeek-human-area
entity: camera.iegeek_live
```

3. Use **Reload image** to show the cached frame. Move the eight handles
   with touch, mouse or arrow keys. Confirm **Save area** or **Clear areas**
   only when you intend to replace the camera's settings.

On standalone cameras the integration sends the coordinates through
ieGeek. It shows the last request the vendor accepted during this
session. Home Assistant may retain these attributes in Recorder.
The integration does not query the active polygon. Delivery to the
camera, persistence and detection behavior remain unverified.

For automations, target the same camera with `iegeek.set_human_area`
(16 alternating x and y percentages from the top left) or
`iegeek.clear_human_area`. Both actions apply immediately without the
card’s confirmation prompt.

## Existing development installations

The separate local service is a development tool. Existing service
entries retain their recorder and settings features. For these entries,
use the saved snapshot camera on the area card. Requests use the local
service and cache the camera acknowledgment.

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
