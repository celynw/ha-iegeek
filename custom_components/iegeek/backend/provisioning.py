"""Optical Wi-Fi payloads. These strings contain credentials and must stay private."""


class ProvisioningError(ValueError):
    """Invalid input to an app-observed QR format."""


def _payload(ssid: str, password: str, token: str, key: str | None = None) -> str:
    fields = [("s", ssid), ("p", password), ("t", token)]
    if key is not None:
        fields.append(("k", key))
    for name, value in fields:
        if not isinstance(value, str) or (not value and name != "p"):
            raise ProvisioningError("Missing provisioning field")
        if any(char in value for char in '"\r\n\0'):
            raise ProvisioningError("Unsupported character in provisioning field")
    return ",".join(f'{name}:"{value}"' for name, value in fields)


def owner_payload(ssid: str, password: str, token: str) -> str:
    """Observed on the GX3S with a vendor-issued setup token."""
    return _payload(ssid, password, token)
