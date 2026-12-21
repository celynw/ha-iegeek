def format_sn(sn: str) -> str:
    """Convert snNum to IoT device UUID."""
    if not sn:
        return ""
    if len(sn) == 9:
        return "0000000" + sn
    return sn[4:]
