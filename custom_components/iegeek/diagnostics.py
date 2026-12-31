"""Report local operational state without identifiers, credentials or media."""


async def async_get_config_entry_diagnostics(hass, entry):
    """Use an explicit allowlist. Never wake the camera or contact the vendor."""
    if "vendor_live" not in entry.data:
        return {"mode": "local_service"}
    relay = getattr(entry, "runtime_data", None)
    if relay is None or relay.closed:
        return {"mode": "standalone", "loaded": False}
    playback = entry.options.get("playback", "hls" if entry.options.get("use_hls") else "auto")
    card = relay.sd_card
    cloud = relay.cloud
    return {
        "mode": "standalone",
        "video": {
            "playback": playback if playback in ("auto", "webrtc", "hls") else "unknown",
            "state": relay.state,
            "subscriptions": len(relay.feeds),
            "retries": relay.reconnects,
            "first_frame_seconds": relay.first_frame_seconds,
        },
        "sd": {
            "pending_reads": len(card._pending),
            "cached_clips": len(card._clips),
        },
        "vendor": None if cloud is None else {
            "status": cloud.status,
            "controls_enabled": cloud.controls,
            "profile_choices": cloud.profile_choices(),
            "last_refresh": cloud.observed.isoformat() if cloud.observed else None,
            "refresh_pending": cloud.cancel_pending is not None,
            "motion_enabled": cloud.push,
            "motion_connected": cloud.connected,
            "listener_retry_pending": cloud.cancel_retry is not None,
        },
    }
