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
        headers=headers,
        data=(
            body_text.encode("utf-8")
            if body is not None
            else None
        ),
        method=method
    )

    try:
        with urllib.request.urlopen(
            request,
            timeout=20
        ) as response:
            result = json.load(response)

    except urllib.error.HTTPError as error:

        print("HTTP status:", error.code)

        try:
            details = json.loads(
                error.read().decode("utf-8")
            )

            print(
                "Bitget error code:",
                details.get("code")
            )

            message = str(details.get("msg", ""))

            for secret in (
                API_KEY,
                SECRET_KEY,
                PASSPHRASE
            ):
                if secret:
                    message = message.replace(
                        secret, "***"
                    )

            print("Bitget message:", message)

        except Exception:
            print("Unable to read error details")

        raise RuntimeError(
            "Demo API request rejected"
        ) from None

    if result.get("code") != "00000":
        raise RuntimeError(
            f"Bitget error: {result.get('code')}"
        )

    return result.get("data")


def demo_get(path, params=None):

    return demo_request(
        "GET",
        path,
        params=params
    )


def demo_post(path, body):

    return demo_request(
        "POST",
        path,
        body=body
    )


def get_symbol_account(symbol):

    if symbol not in SYMBOLS:
        raise RuntimeError("Invalid symbol")

    return demo_get(
        "/api/v2/mix/account/account",
        {
            "symbol": symbol,
            "productType": PRODUCT_TYPE,
            "marginCoin": MARGIN_COIN
        }
    )

def ensure_100x_leverage(symbol):

    account = get_symbol_account(symbol)

    if account.get("posMode") != "hedge_mode":
        raise RuntimeError("Unexpected position mode")

    if account.get("marginMode") != "crossed":
        raise RuntimeError("Unexpected margin mode")

    leverage = positive_number(
        account["crossedMarginLeverage"]
    )

    if leverage == 100:
        return account

    if get_live_positions(symbol):
        raise RuntimeError(
            "Cannot change leverage with existing position"
        )

    print("SETTING LEVERAGE:", symbol, "100x")

    demo_post(
        "/api/v2/mix/account/set-leverage",
        {
            "symbol": symbol,
            "productType": PRODUCT_TYPE,
            "marginCoin": MARGIN_COIN,
            "leverage": "100"
        }
    )

    updated = get_symbol_account(symbol)

    if positive_number(
        updated["crossedMarginLeverage"]
    ) != 100:
        raise RuntimeError(
            "100x leverage verification failed"
        )

    if updated.get("marginMode") != "crossed":
        raise RuntimeError("Unexpected margin mode")

    if updated.get("posMode") != "hedge_mode":
        raise RuntimeError("Unexpected position mode")

    print("LEVERAGE VERIFIED:", symbol, "100x")

    return updated



def get_history_positions(start_time, end_time):

    return demo_get(
        "/api/v2/mix/position/history-position",
        {
            "productType": PRODUCT_TYPE,
            "startTime": str(start_time),
            "endTime": str(end_time),
            "limit": "100"
        }
    )


def place_order(
    symbol,
    direction,
    size,
    price,
    stop,
    target,
    client_oid
):

    if symbol not in SYMBOLS:
        raise RuntimeError("Invalid symbol")

    if direction not in ("LONG", "SHORT"):
        raise RuntimeError("Invalid direction")

    order_size = positive_number(size)
    order_price = positive_number(price)
    stop_price = positive_number(stop)
    target_price = positive_number(target)

    if direction == "LONG":
        if not stop_price < order_price < target_price:
            raise RuntimeError(
                "Invalid LONG stop or target"
            )

    if direction == "SHORT":
        if not target_price < order_price < stop_price:
            raise RuntimeError(
                "Invalid SHORT stop or target"
            )

    if not client_oid:
        raise RuntimeError("Missing client order ID")

    account = get_symbol_account(symbol)

    if account.get("posMode") != "hedge_mode":
        raise RuntimeError("Unexpected position mode")

    if account.get("marginMode") != "crossed":
        raise RuntimeError("Unexpected margin mode")

    leverage = positive_number(
        account["crossedMarginLeverage"]
    )

    if leverage != 100:
    raise RuntimeError("Actual leverage must be 100x")
    side = "buy" if direction == "LONG" else "sell"

    body = {
        "symbol": symbol,
        "productType": PRODUCT_TYPE,
        "marginMode": "crossed",
        "marginCoin": MARGIN_COIN,
        "size": str(size),
        "price": str(price),
        "side": side,
        "tradeSide": "open",
        "orderType": "limit",
        "force": "fok",
        "clientOid": client_oid,
        "presetStopLossPrice": str(stop)
    }

    return demo_post(
        "/api/v2/mix/order/place-order",
        body
    )

# =========================
# V4.1 DYNAMIC PROTECTION
# =========================

def get_live_positions(symbol):

    if symbol not in SYMBOLS:
        raise RuntimeError("Invalid symbol")

    result = demo_get(
        "/api/v2/mix/position/all-position",
        {
            "productType": PRODUCT_TYPE,
            "marginCoin": MARGIN_COIN
        }
    )

    if not isinstance(result, list):
        raise RuntimeError("Invalid positions response")

    return [
        p for p in result
        if p.get("symbol") == symbol
        and float(p["total"]) > 0
    ]


def place_partial_take_profit(
    symbol,
    direction,
    size,
    target,
    client_oid
):

    if symbol not in SYMBOLS:
        raise RuntimeError("Invalid symbol")

    if direction not in ("LONG", "SHORT"):
        raise RuntimeError("Invalid direction")

    positive_number(size)
    positive_number(target)

    if not client_oid:
        raise RuntimeError("Missing client order ID")

    hold_side = (
        "long" if direction == "LONG"
        else "short"
    )

    positions = [
        p for p in get_live_positions(symbol)
        if p.get("holdSide") == hold_side
    ]

    if len(positions) != 1:
        raise RuntimeError("Position not confirmed")

    position_size = positive_number(
        positions[0]["total"]
    )

    if float(size) >= position_size:
        raise RuntimeError(
            "Partial TP must be smaller than position"
        )

    body = {
        "symbol": symbol,
        "productType": PRODUCT_TYPE,
        "marginCoin": MARGIN_COIN,
        "planType": "profit_plan",
        "triggerPrice": str(target),
        "triggerType": "fill_price",
        "executePrice": "0",
        "holdSide": hold_side,
        "size": str(size),
        "clientOid": client_oid
    }

    return demo_post(
        "/api/v2/mix/order/place-tpsl-order",
        body
    )


# =========================
# ORB V3.2 FULL TAKE PROFIT
# =========================

def place_full_take_profit(
    symbol,
    direction,
    size,
    target,
    client_oid
):

    if symbol not in SYMBOLS:
        raise RuntimeError("Invalid symbol")

    if direction not in ("LONG", "SHORT"):
        raise RuntimeError("Invalid direction")

    requested_size = positive_number(size)
    target_price = positive_number(target)

    if not client_oid:
        raise RuntimeError("Missing client order ID")

    hold_side = (
        "long" if direction == "LONG"
        else "short"
    )

    positions = [
        p for p in get_live_positions(symbol)
        if p.get("holdSide") == hold_side
    ]

    if len(positions) != 1:
        raise RuntimeError(
            "Position not uniquely confirmed"
        )

    position = positions[0]

    position_size = positive_number(
        position["total"]
    )

    entry_price = positive_number(
        position["openPriceAvg"]
    )

    if not math.isclose(
        requested_size,
        position_size,
        rel_tol=0,
        abs_tol=1e-8
    ):
        raise RuntimeError(
            "Full TP size mismatch"
        )

    if direction == "LONG":
        if target_price <= entry_price:
            raise RuntimeError(
                "Invalid LONG take profit"
            )

    if direction == "SHORT":
        if target_price >= entry_price:
            raise RuntimeError(
                "Invalid SHORT take profit"
            )

    body = {
        "symbol": symbol,
        "productType": PRODUCT_TYPE,
        "marginCoin": MARGIN_COIN,
        "planType": "profit_plan",
        "triggerPrice": str(target),
        "triggerType": "fill_price",
        "executePrice": "0",
        "holdSide": hold_side,
        "size": str(size),
        "clientOid": client_oid
    }

    print("===== ORB FULL TAKE PROFIT =====")
    print("SYMBOL:", symbol)
    print("DIRECTION:", direction)
    print("POSITION SIZE:", position_size)
    print("TARGET PRICE:", target_price)
    print("TP COVERAGE: 100%")

    result = demo_post(
        "/api/v2/mix/order/place-tpsl-order",
        body
    )

    if not isinstance(result, dict):
        raise RuntimeError(
            "Invalid full TP response"
        )

    if not result.get("orderId"):
        raise RuntimeError(
            "Full TP order ID missing"
        )

    return result



# =========================
# V3.2 TIME EXIT EXECUTION
# =========================

def close_position_market(
    symbol,
    direction,
    expected_size
):

    if symbol not in SYMBOLS:
        raise RuntimeError("Invalid close symbol")

    if direction not in ("LONG", "SHORT"):
        raise RuntimeError("Invalid close direction")

    expected_size = positive_number(expected_size)

    hold_side = (
        "long" if direction == "LONG"
        else "short"
    )

    account = get_symbol_account(symbol)

    if account.get("posMode") != "hedge_mode":
        raise RuntimeError("Unexpected position mode")

    positions = [
        p for p in get_live_positions(symbol)
        if p.get("holdSide") == hold_side
    ]

    if not positions:
        print("POSITION ALREADY CLOSED")
        return {"already_closed": True}

    if len(positions) != 1:
        raise RuntimeError("Ambiguous live position")

    actual_size = positive_number(
        positions[0]["total"]
    )

    if not math.isclose(
        actual_size,
        expected_size,
        rel_tol=0,
        abs_tol=1e-8
    ):
        raise RuntimeError(
            "Position size changed before close"
        )

    body = {
        "symbol": symbol,
        "productType": PRODUCT_TYPE,
        "holdSide": hold_side
    }

    print("===== TIME EXIT =====")
    print("SYMBOL:", symbol)
    print("DIRECTION:", direction)
    print("SIZE:", actual_size)

    result = demo_post(
        "/api/v2/mix/order/close-positions",
        body
    )

    if not isinstance(result, dict):
        raise RuntimeError("Invalid close response")

    failures = result.get("failureList")
    successes = result.get("successList")

    if not isinstance(failures, list):
        raise RuntimeError("Invalid close failure list")

    if failures:
        raise RuntimeError("Market close failed")

    if not isinstance(successes, list):
        raise RuntimeError("Invalid close success list")

    if not successes:
        raise RuntimeError("Close order not confirmed")

    for item in successes:

        if item.get("symbol") != symbol:
            raise RuntimeError("Close symbol mismatch")

        if not item.get("orderId"):
            raise RuntimeError("Missing close order ID")

    print("MARKET CLOSE ORDER ACCEPTED")

    for attempt in range(5):

        remaining = [
            p for p in get_live_positions(symbol)
            if p.get("holdSide") == hold_side
        ]

        if not remaining:
            print("POSITION CLOSED VERIFIED")
            return result

        time.sleep(2)

    raise RuntimeError(
        "Position closure not confirmed"
    )



def modify_stop_loss(
    symbol,
    direction,
    order_id,
    old_stop,
    new_stop,
    size,
    plan_type
):

    if symbol not in SYMBOLS:
        raise RuntimeError("Invalid symbol")

    if direction not in ("LONG", "SHORT"):
        raise RuntimeError("Invalid direction")

    if plan_type not in ("loss_plan", "pos_loss"):
        raise RuntimeError("Invalid stop plan type")

    if not order_id:
        raise RuntimeError("Missing stop order ID")

    old_price = positive_number(old_stop)
    new_price = positive_number(new_stop)

    if direction == "LONG":
        if new_price < old_price:
            raise RuntimeError(
                "LONG stop cannot move backward"
            )

    if direction == "SHORT":
        if new_price > old_price:
            raise RuntimeError(
                "SHORT stop cannot move backward"
            )

    if plan_type == "pos_loss":
        size_text = ""
    else:
        positive_number(size)
        size_text = str(size)

    body = {
        "symbol": symbol,
        "productType": PRODUCT_TYPE,
        "marginCoin": MARGIN_COIN,
        "orderId": str(order_id),
        "triggerPrice": str(new_stop),
        "triggerType": "fill_price",
        "executePrice": "0",
        "size": size_text
    }

    return demo_post(
        "/api/v2/mix/order/modify-tpsl-order",
        body
    )
def get_history_protection_orders(symbol, start_time):

    if symbol not in SYMBOLS:
        raise RuntimeError("Invalid symbol")

    result = demo_get(
        "/api/v2/mix/order/orders-plan-history",
        {
            "symbol": symbol,
            "productType": PRODUCT_TYPE,
            "planType": "profit_loss",
            "startTime": str(start_time),
            "endTime": str(int(time.time() * 1000)),
            "limit": "100"
        }
    )

    if not isinstance(result, dict):
        raise RuntimeError(
            "Invalid protection history response"
        )

    if "entrustedList" not in result:
        raise RuntimeError(
            "Missing protection history list"
        )

    records = result["entrustedList"] or []

    if not isinstance(records, list):
        raise RuntimeError(
            "Invalid protection history records"
        )

    if len(records) >= 100:
        raise RuntimeError(
            "Protection history pagination required"
        )

    return records
def inspect_stop_plans():

    print("\n===== STOP PLAN DIAGNOSTICS =====")

    start_time = int(time.time() * 1000) - 86400000

    for symbol in SYMBOLS:

        print("\nSYMBOL:", symbol)

        positions = get_live_positions(symbol)

        print("LIVE POSITIONS:")
        print(json.dumps(positions, indent=2))

        pending = demo_get(
            "/api/v2/mix/order/orders-plan-pending",
            {
                "symbol": symbol,
                "productType": PRODUCT_TYPE,
                "planType": "profit_loss",
                "limit": "100"
            }
        )

        print("PENDING PROTECTION:")
        print(json.dumps(pending, indent=2))

        history = get_history_protection_orders(
            symbol,
            start_time
        )

        print("PROTECTION HISTORY:")
        print(json.dumps(history, indent=2))

    print("STOP PLAN DIAGNOSTICS COMPLETED")
    print("NO ORDERS WERE PLACED")
def test_post():

    account = get_symbol_account("BTCUSDT")

    if account.get("marginMode") != "crossed":
        raise RuntimeError("Unexpected margin mode")

    leverage = str(account["crossedMarginLeverage"])

    result = demo_post(
        "/api/v2/mix/account/set-leverage",
        {
            "symbol": "BTCUSDT",
            "productType": PRODUCT_TYPE,
            "marginCoin": MARGIN_COIN,
            "leverage": leverage
        }
    )

    print("POST RESPONSE:", result)

    updated = get_symbol_account("BTCUSDT")

    if str(updated.get("crossedMarginLeverage")) != leverage:
        raise RuntimeError("Leverage verification failed")

    print("POST SIGNATURE TEST PASSED")
    print("Leverage unchanged:", leverage)
    print("No orders were placed.")


def test_history():

    end_time = int(time.time() * 1000)
    start_time = end_time - 86400000

    result = get_history_positions(
        start_time,
        end_time
    )

    print("\n===== HISTORY POSITIONS =====")

    print(
        json.dumps(
            result,
            indent=2,
            ensure_ascii=False
        )
    )

    print("HISTORY REQUEST COMPLETED")


def main():

    print("===== DEMO EXECUTION MODULE =====")

    for symbol in SYMBOLS:

        account = get_symbol_account(symbol)

        print("\nSymbol:", symbol)
        print("Position mode:", account.get("posMode"))
        print("Margin mode:", account.get("marginMode"))

        print(
            "Current leverage:",
            account.get("crossedMarginLeverage")
        )

        if account.get("posMode") != "hedge_mode":
            raise RuntimeError("Unexpected position mode")

        if account.get("marginMode") != "crossed":
            raise RuntimeError("Unexpected margin mode")

    print("\nEXECUTION MODULE READ CHECK PASSED")
    print("No orders were placed.")


if __name__ == "__main__":
    main()
    test_history()
    inspect_stop_plans()

    print("\n===== EXECUTION MODULE READY =====")
    print("Order function loaded:", callable(place_order))
    print("Automatic order submission is not enabled.")
