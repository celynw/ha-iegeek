"""Optical setup for the GB account route. Never log a response or QR payload."""

from base64 import b64encode
from copy import deepcopy
from datetime import UTC, datetime
import hmac
from secrets import randbelow
from urllib.parse import urlencode

from .cloud import account

_TOKEN_PATH = "/v1/app/token/get"


def setup_token(email, password):
    """Use a short-lived login for setup and the post-scan device listing."""
    client = account(email.strip(), password)
    try:
        if not client.authenticate() or not client.BASE_URL.startswith("https://"):
            raise ValueError
        token = _request_token(client)
        return token, deepcopy(client.session_data)
    finally:
        client._session.close()


def _request_token(client):
    """Issue the app's authenticated GET, with no Wi-Fi information."""
    now = datetime.now(UTC)
    millis = str(int(now.timestamp() * 1000))
    session = client.session_data
    profile = client.app_profile
    params = {
        "phoneType": "a", "sourceApp": profile.source_app,
        "appVer": profile.app_version, "appVerCode": profile.app_version_code,
        "lngType": "en", "t": millis, "countryCode": "GB", "phoneCode": "44",
        "signatureMethod": "HMAC-SHA1", "signatureVersion": "1.0",
        "signatureNonce": millis, "userID": str(session["userID"]),
        "timestamp": now.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        # This field uses standard time, including during British Summer Time.
        "region": "Europe/London", "timezone": "UTC0:0",
    }
    key = session["userToken"]
    params["signature"] = client._generate_api_signature(urlencode(params), key)
    nonce = str(100000 + randbelow(900000))
    message = (f"api=/ppstrongs/{_TOKEN_PATH}|X-Ca-Key={key}"
               f"|X-Ca-Timestamp={millis}|X-Ca-Nonce={nonce}")
    headers = {
        "X-Ca-Key": key, "X-Ca-Timestamp": millis, "X-Ca-Nonce": nonce,
        "X-Ca-Sign": b64encode(hmac.digest(key.encode(), message.encode(), "sha1")).decode(),
    }
    response = client._session.get(client.BASE_URL.rstrip("/") + _TOKEN_PATH,
                                   params=params, headers=headers, timeout=15, allow_redirects=False)
    if response.status_code != 200:
        raise ValueError
    data = response.json()
    token = data.get("token")
    if (str(data.get("resultCode")) != "1001" or not isinstance(token, str)
            or not token or len(token) > 512 or any(c in token for c in '"\r\n\0')):
        raise ValueError
    return token
