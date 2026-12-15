import os
import time
import math
import hmac
import hashlib
import base64
import json
import urllib.request
import urllib.error
import urllib.parse

BASE_URL = "https://api.bitget.com"

API_KEY = os.environ.get("BITGET_DEMO_API_KEY")
SECRET_KEY = os.environ.get("BITGET_DEMO_SECRET_KEY")
PASSPHRASE = os.environ.get("BITGET_DEMO_PASSPHRASE")

PRODUCT_TYPE = "USDT-FUTURES"
MARGIN_COIN = "USDT"

MAX_LEVERAGE = 100

SYMBOLS = [
    "BTCUSDT",
    "ETHUSDT",
    "SOLUSDT"
]

def positive_number(value):

    try:
        result = float(value)

    except (TypeError, ValueError, OverflowError):
        raise RuntimeError(
            "Invalid numeric value"
        ) from None

    if not math.isfinite(result) or result <= 0:
        raise RuntimeError(
            "Invalid positive numeric value"
        )

    return result
def demo_request(method, path, params=None, body=None):

    if not all([API_KEY, SECRET_KEY, PASSPHRASE]):
        raise RuntimeError("Missing Demo credentials")

    method = method.upper()

    if method not in ("GET", "POST"):
        raise RuntimeError("Invalid HTTP method")

    timestamp = str(int(time.time() * 1000))

    request_path = path

    if params:
        request_path += "?" + urllib.parse.urlencode(params)

    body_text = ""

    if body is not None:
        body_text = json.dumps(
            body,
            separators=(",", ":")
        )

    message = (
        timestamp
        + method
        + request_path
        + body_text
    )

    signature = base64.b64encode(
        hmac.new(
            SECRET_KEY.encode("utf-8"),
            message.encode("utf-8"),
            hashlib.sha256
        ).digest()
    ).decode("utf-8")

    headers = {
        "ACCESS-KEY": API_KEY,
        "ACCESS-SIGN": signature,
        "ACCESS-TIMESTAMP": timestamp,
        "ACCESS-PASSPHRASE": PASSPHRASE,
        "Content-Type": "application/json",
        "paptrading": "1",
        "locale": "en-US"
    }

    request = urllib.request.Request(
        BASE_URL + request_path,
