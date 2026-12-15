
import os
import time
import math
import json
import hashlib
import urllib.request
import urllib.parse

from decimal import Decimal, ROUND_DOWN, ROUND_UP
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from monitor import (
    get_candles,
    get_multi_candles,
    analyze_signal,
    SYMBOLS,
    CAPITAL,
    MAX_RISK,
    MAX_DAILY_LOSS,
    MAX_LEVERAGE,
    MAX_POSITIONS,
    VERSION
)

from risk import (
    ENTRY_FEE,
    EXIT_FEE,
    SLIPPAGE,
    MIN_RR,
    ORB_MIN_RR,
    ORB_BREAKEVEN_R,
    ORB_TP1_R,
    ORB_TP1_RATIO,
    ORB_TRAIL_START_R,
    build_risk_plan,
    risk_per_unit,
    profit_per_unit,
    calculate_rr,
    calculate_target
)
from execution import (
    ensure_100x_leverage,
    demo_get,
    get_symbol_account,
    get_history_positions,
    place_order,
    get_live_positions,
    place_partial_take_profit,
    place_full_take_profit,
    close_position_market,
    modify_stop_loss,
    get_history_protection_orders
)

from position_manager import (
    TP1_R,
    TP1_RATIO,
    TRAIL_START_R,
    calculate_breakeven,
    calculate_position_targets,
    calculate_trailing_stop,
    calculate_current_r,
    price_reached,
    improve_stop
)
from protection import (
    verify_protection,
    get_protection_orders
)
from contracts import fetch_contracts
from entry_guard import (
    validate_entry,
    validate_fill
)
from market_space import (
    calculate_atr,
    find_structure_levels
)

from state_store import (
    load_state,
    save_state,
    block_execution
)

MODE = os.environ.get("TRADER_MODE", "check")
EXECUTION_ENABLED = True

STRATEGY_MAX_AGE = {
    "A": 900000,
    "B": 900000,
    "C": 900000,
    "D": 120000
}
STRATEGY_MIN_RR = {
    "A": 3.0,
    "B": 3.0,
    "C": MIN_RR,
    "D": ORB_MIN_RR
}

ABC_FIXED_RR = {
    "A": 3.0,
    "B": 3.0
}

ABC_RESEARCH_RR = (3.0, 5.0)

ABC_EXECUTION_ENABLED = True

PRODUCT_TYPE = "USDT-FUTURES"
MARGIN_COIN = "USDT"

CONTRACTS = {}

def number(value):

    result = float(value)

    if not math.isfinite(result):
        raise RuntimeError("Invalid numeric value")

    return result


def round_step(value, step, upward=False):

    value = Decimal(str(value))
    step = Decimal(str(step))

    rounding = ROUND_UP if upward else ROUND_DOWN

    result = (
        (value / step).to_integral_value(
            rounding=rounding
        ) * step
    )

    return format(result, "f")


def send_telegram(message):

    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")

    if not token or not chat_id:
        print("Telegram secrets missing")
        return

    payload = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": message
    }).encode("utf-8")

    url = (
        f"https://api.telegram.org/bot{token}"
        "/sendMessage"
    )

    request = urllib.request.Request(
        url,
        data=payload,
        method="POST"
    )

    try:
        with urllib.request.urlopen(
            request, timeout=20
        ) as response:

            result = json.load(response)

        print("Telegram:", result.get("ok"))

    except Exception:
        print("Telegram notification failed")


def account_snapshot():

    accounts = demo_get(
        "/api/v2/mix/account/accounts",
        {"productType": PRODUCT_TYPE}
    )

    if not isinstance(accounts, list):
        raise RuntimeError("Invalid account response")

    account = next(
        (
            a for a in accounts
            if a.get("marginCoin") == MARGIN_COIN
        ),
        None
    )

    if account is None:
        raise RuntimeError("USDT account missing")

    positions = demo_get(
        "/api/v2/mix/position/all-position",
        {
            "productType": PRODUCT_TYPE,
            "marginCoin": MARGIN_COIN
        }
    )

    if not isinstance(positions, list):
        raise RuntimeError("Invalid position response")

    active = [
        p for p in positions
        if number(p["total"]) > 0
    ]

    orders = demo_get(
        "/api/v2/mix/order/orders-pending",
        {"productType": PRODUCT_TYPE}
    )

    if not isinstance(orders, dict):
        raise RuntimeError("Invalid pending response")

    if "entrustedList" not in orders:
        raise RuntimeError("Missing pending list")

    pending = orders["entrustedList"] or []

    if not isinstance(pending, list):
        raise RuntimeError("Invalid pending list")

    if len(pending) >= 100:
        raise RuntimeError("Pagination required")

    return {
        "equity": number(account["accountEquity"]),
        "available": number(account["available"]),
        "positions": active,
        "pending": pending
    }


def daily_loss():

    now = datetime.now(timezone.utc)

    start = now.replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0
    )

    result = get_history_positions(
        int(start.timestamp() * 1000),
        int(now.timestamp() * 1000)
    )

    if not isinstance(result, dict):
        raise RuntimeError("Invalid history response")

    records = result.get("list")

    if not isinstance(records, list):
        raise RuntimeError("Invalid history list")

    if len(records) >= 100:
        raise RuntimeError("History pagination required")

    loss = 0.0
    net_profit = 0.0

    for position in records:

        pnl = number(position["netProfit"])

        net_profit += pnl

        if pnl < 0:
            loss += abs(pnl)

    return loss, net_profit




def open_position_risk(snapshot):

    state, _ = load_state()
    records = state["positions"]

    total_risk = 0.0

    active_symbols = {
        p["symbol"]
        for p in snapshot["positions"]
    }

    for symbol in SYMBOLS:

        plans = get_protection_orders(symbol)

        if len(plans) >= 100:
            raise RuntimeError(
                "Protection pagination required"
            )

        if plans and symbol not in active_symbols:
            raise RuntimeError(
                f"Residual protection orders: {symbol}"
            )

    for position in snapshot["positions"]:

        symbol = position["symbol"]
        side = position["holdSide"]

        if symbol not in CONTRACTS:
            raise RuntimeError("Unknown position symbol")

        if side not in ("long", "short"):
            raise RuntimeError("Invalid position side")

        direction = (
            "LONG" if side == "long"
            else "SHORT"
        )

        key = symbol + ":" + direction

        record = records.get(key)

        if record is None:
            raise RuntimeError(
                f"Unmanaged position: {key}"
            )

        size = number(position["total"])
        entry = number(position["openPriceAvg"])
        stop = number(record["current_stop"])

        if min(size, entry, stop) <= 0:
            raise RuntimeError("Invalid position data")

        if not math.isclose(
            size,
            number(record["remaining_size"]),
            rel_tol=0,
            abs_tol=1e-8
        ):
            raise RuntimeError(
                f"Position size mismatch: {key}"
            )

        status = record.get("status")

        if status not in (
            "ACTIVE",
            "BREAKEVEN",
            "TRAILING"
        ):
            raise RuntimeError(
                f"Unresolved position state: {key}"
            )

        tp1_completed = record.get(
            "tp1_completed", False
        )

        breakeven_activated = record.get(
            "breakeven_activated", False
        )

        if status in ("BREAKEVEN", "TRAILING"):
            if not breakeven_activated:
                raise RuntimeError(
                    "Breakeven state inconsistent"
                )

        if status == "TRAILING":
            if not tp1_completed:
                raise RuntimeError(
                    "TP1 state inconsistent"
                )

        if tp1_completed:
            target_size = 0.0
        else:
            target_size = number(
                record["tp1_size"]
            )

        expected = {
            "symbol": symbol,
            "direction": direction,
            "size": str(size),
            "stop": str(stop),
            "target": str(record["tp1_price"]),
            "target_size": str(target_size)
        }

        protection = verify_protection(expected)

        if not protection.get("verified"):
            raise RuntimeError(
                f"Protection not verified: {key}"
            )

        actual_stop_ids = {
            str(x) for x in protection["stop_ids"]
        }

        saved_stop_ids = {
            str(x)
            for x in record.get("stop_order_ids", [])
        }

        if actual_stop_ids != saved_stop_ids:
            raise RuntimeError("Stop identity mismatch")

        actual_target_ids = {
            str(x) for x in protection["target_ids"]
        }

        saved_target_ids = {
            str(x)
            for x in record.get("target_order_ids", [])
        }

        if actual_target_ids != saved_target_ids:
            raise RuntimeError("Target identity mismatch")

        if direction == "LONG":

            price_loss = entry - stop

        else:

            price_loss = stop - entry

        estimated_cost = (
            entry * (ENTRY_FEE + SLIPPAGE)
            + stop * (EXIT_FEE + SLIPPAGE)
        )

        stop_risk = size * max(
            0.0,
            price_loss + estimated_cost
        )

        unrealized_loss = max(
            0.0,
            -number(position["unrealizedPL"])
        )

        reserved = max(
            stop_risk,
            unrealized_loss
        )

        total_risk += reserved

        print("===== POSITION RISK =====")
        print("SYMBOL:", symbol)
        print("STATUS:", status)
        print("REMAINING SIZE:", size)
        print("CURRENT STOP:", stop)
        print("STOP RISK:", round(stop_risk, 4))
        print("RESERVED RISK:", round(reserved, 4))

    return total_risk

def check_candidate(signal, snapshot):

    if signal.get("research_only") is True:
        return False, "Research signal only"

    if signal.get("execution_allowed") is False:
        return False, "Signal execution disabled"

    if (
        signal["strategy"] in ("A", "B", "C")
        and not ABC_EXECUTION_ENABLED
    ):
        return False, "ABC execution disabled"

    symbol = signal["symbol"]
    strategy = signal["strategy"]
    if strategy not in STRATEGY_MAX_AGE:
        return False, "Unsupported strategy"

    if symbol not in CONTRACTS:
        return False, "Unsupported symbol"

    if snapshot["equity"] <= 0:
        return False, "No equity"

    if snapshot["available"] <= 0:
        return False, "No available balance"

    if len(snapshot["positions"]) >= MAX_POSITIONS:
        return False, "Maximum positions reached"

    if snapshot["pending"]:
        return False, "Pending orders require review"

    if any(
        p["symbol"] == symbol
        for p in snapshot["positions"]
    ):
        return False, "Existing position"

    age = (
        int(time.time() * 1000)
        - int(signal["candle_time"])
    )

    max_age = STRATEGY_MAX_AGE[strategy]

    if age < 0 or age >= max_age:
        return False, "Signal expired"

    if (
        number(signal["net_rr"]) + 1e-9
        < STRATEGY_MIN_RR[strategy]
    ):
        return False, "Signal RR too low"

    print("APPROVED STRATEGY:", strategy)
    print("SIGNAL AGE:", age)
    print("MAX SIGNAL AGE:", max_age)

    return True, "Approved"

# ==========================================
# MA STRATEGY AB V4.0 EXIT PLAN
# ==========================================

from decimal import Decimal, ROUND_DOWN

AB_TP1_R = 1.0
AB_TP2_R = 2.0

AB_TP1_RATIO = 0.30
AB_TP2_RATIO = 0.50
AB_RUNNER_RATIO = 0.20

AB_TRAIL_START_R = 3.0
AB_MAX_HOLD_HOURS = 12


def ab_round_quantity(quantity, step):

    quantity = Decimal(str(quantity))
    step = Decimal(str(step))

    return (
        (quantity / step).to_integral_value(
            rounding=ROUND_DOWN
        ) * step
    )


def ab_target_for_net_rr(
    entry,
    stop,
    direction,
    required_rr
):

    entry = float(entry)
    stop = float(stop)

    if direction not in ("LONG", "SHORT"):
        raise ValueError("Invalid AB direction")

    if entry <= 0 or stop <= 0:
        raise ValueError("Invalid AB prices")

    if direction == "LONG" and stop >= entry:
        raise ValueError("Invalid LONG stop")

    if direction == "SHORT" and stop <= entry:
        raise ValueError("Invalid SHORT stop")

    distance = abs(entry - stop)

    low = 0.0
    high = distance

    def target_at(offset):

        return (
            entry + offset
            if direction == "LONG"
            else entry - offset
        )

    for _ in range(60):

        target = target_at(high)

        if target <= 0:
            raise ValueError(
                "Invalid AB target price"
            )

        rr = calculate_rr(
            entry,
            stop,
            target,
            direction
        )

        if rr >= required_rr:
            break

        high *= 2

        if direction == "SHORT":

            high = min(
                high,
                entry * 0.999999
            )

    else:

        raise ValueError(
            "Cannot calculate AB target"
        )

    for _ in range(60):

        middle = (low + high) / 2

        target = target_at(middle)

        rr = calculate_rr(
            entry,
            stop,
            target,
            direction
        )

        if rr >= required_rr:
            high = middle

        else:
            low = middle

    return target_at(high)


def build_ab_exit_plan(
    symbol,
    direction,
    entry,
    stop,
    actual_size
):

    spec = CONTRACTS[symbol]

    size = Decimal(str(actual_size))

    step = Decimal(
        str(spec["size_step"])
    )

    min_size = Decimal(
        str(spec["min_size"])
    )

    min_notional = Decimal(
        str(spec["min_notional"])
    )

    tp1_size = ab_round_quantity(
        size * Decimal("0.30"),
        step
    )

    tp2_size = ab_round_quantity(
        size * Decimal("0.50"),
        step
    )

    runner_size = (
        size - tp1_size - tp2_size
    )

    tp1 = ab_target_for_net_rr(
        entry,
        stop,
        direction,
        AB_TP1_R
    )

    tp2 = ab_target_for_net_rr(
        entry,
        stop,
        direction,
        AB_TP2_R
    )

    trail_start = ab_target_for_net_rr(
        entry,
        stop,
        direction,
        AB_TRAIL_START_R
    )

    breakeven = ab_target_for_net_rr(
        entry,
        stop,
        direction,
        0.0
    )

    tp1_price = round_step(
        tp1,
        spec["price_step"],
        upward=direction == "LONG"
    )

    tp2_price = round_step(
        tp2,
        spec["price_step"],
        upward=direction == "LONG"
    )

    for qty, price in (
        (tp1_size, tp1_price),
        (tp2_size, tp2_price),
        (runner_size, entry)
    ):

        if qty < min_size:

            raise ValueError(
                "AB split size below minimum"
            )

        if qty % step != 0:

            raise ValueError(
                "AB invalid quantity step"
            )

        notional = (
            qty * Decimal(str(price))
        )

        if notional < min_notional:

            raise ValueError(
                "AB split notional below minimum"
            )

    return {

        "management_mode": "AB_PARTIAL_V40",

        "initial_size": float(size),

        "remaining_size": float(size),

        "initial_stop": float(stop),

        "current_stop": float(stop),

        "tp1_price": float(tp1_price),
        "tp1_size": float(tp1_size),
        "tp1_completed": False,
        "tp1_order_id": None,

        "tp2_price": float(tp2_price),
        "tp2_size": float(tp2_size),
        "tp2_completed": False,
        "tp2_order_id": None,

        "runner_size": float(runner_size),

        "breakeven_price": breakeven,
        "breakeven_activated": False,

        "trail_start_price": trail_start,
        "trailing_activated": False,

        "status": "TP1_PENDING"
    }

def build_order(signal, snapshot, risk_budget, live_price=None):

    symbol = signal["symbol"]
    direction = signal["direction"]
    strategy = signal["strategy"]

    if direction not in ("LONG", "SHORT"):
        raise RuntimeError("Invalid direction")

 spec = CONTRACTS[symbol]

 if not (
    number(spec["min_leverage"])
    <= 100
    <= min(
        MAX_LEVERAGE,
        number(spec["max_leverage"])
    )
):
    raise RuntimeError(
        f"{symbol} does not support 100x leverage"
    )

account = ensure_100x_leverage(symbol)

    if account.get("posMode") != "hedge_mode":
        raise RuntimeError("Unexpected position mode")

    if account.get("marginMode") != "crossed":
        raise RuntimeError("Unexpected margin mode")

    leverage = number(
        account["crossedMarginLeverage"]
    )

    exchange_min_leverage = number(
        spec["min_leverage"]
    )

    exchange_max_leverage = number(
        spec["max_leverage"]
    )

    allowed_max_leverage = min(
        MAX_LEVERAGE,
        exchange_max_leverage
    )

    if not exchange_min_leverage <= leverage <= allowed_max_leverage:
        raise RuntimeError("Invalid leverage")
    is_long = direction == "LONG"

    required_rr = STRATEGY_MIN_RR[strategy]

   
    price_text = round_step(
        signal["entry"] if live_price is None else live_price,
        spec["price_step"],
        upward=(
            not is_long
            if live_price is None
            else is_long
        )
    )


    stop_text = round_step(
        signal["stop"],
        spec["price_step"],
        upward=not is_long
    )

    price = number(price_text)
    stop = number(stop_text)

    margin_size = (
        snapshot["available"] * 0.80
        / (
            price / leverage
            + price * ENTRY_FEE
        )
    )

    try:

        plan = build_risk_plan(
            entry=price,
            stop=stop,
            direction=direction,
            risk_budget=risk_budget,
            max_notional=margin_size * price,
            required_rr=required_rr
        )

        
        if strategy == "D":

            orb_target = calculate_target(
                price,
                stop,
                direction,
                ORB_TP1_R
            )

            target_text = round_step(
                orb_target,
                spec["price_step"],
                upward=is_long
            )

            print("ORB MARKET FILTER: ADVISORY")
            print(
                "MARKET REFERENCE RR:",
                signal.get("market_reference_rr")
            )
            print(
                "MARKET WARNINGS:",
                signal.get("market_warnings", [])
            )

        else:

            target_text = round_step(
                plan["target"],
                spec["price_step"],
                upward=is_long
            )

        
        target = number(target_text)

        
        if (
            strategy in ("A", "B", "C")
            and signal.get("market_space_mode") != "ADVISORY"
        ):

            if "market_target" not in signal:

                raise RuntimeError(
                    "Missing market profit space validation"
                )

            market_target = number(
                signal["market_target"]
            )

            if is_long and target > market_target:
                raise RuntimeError(
                    "Target exceeds market profit space"
                )

            if not is_long and target < market_target:
                raise RuntimeError(
                    "Target exceeds market profit space"
                )

            market_rr = calculate_rr(
                price,
                stop,
                market_target,
                direction
            )

            if market_rr + 1e-9 < required_rr:
                raise RuntimeError(
                    "Insufficient market RR after rounding"
                )

        unit_risk = risk_per_unit(
            price, stop
        )

        unit_profit = profit_per_unit(
            price, target
        )

        net_rr = calculate_rr(
            price,
            stop,
            target,
            direction
        )

    except ValueError as error:
        raise RuntimeError(
            f"Risk plan rejected: {error}"
        ) from error

    if net_rr + 1e-9 < required_rr:
        raise RuntimeError(
            "Rounded RR below strategy minimum"
        )

   
    if (
        strategy in ("A", "B", "C")
        and signal.get("execution_allowed") is True
        and signal.get("research_only") is False
    ):

        quantity = plan["quantity"]

        print("ABC EXECUTION RISK BUDGET:", risk_budget)

    else:

        quantity = min(
            plan["quantity"],
            number(signal["quantity"])
        )


    max_order_size = spec.get("max_order_size")

    if max_order_size is not None:
        quantity = min(
            quantity,
            number(max_order_size)
        )
    else:
        print(
            "WARNING: Exchange maximum order size unavailable",
            symbol
        )

    size_text = round_step(
        quantity,
        spec["size_step"]
    )

    size = number(size_text)

    if size < number(spec["min_size"]):
        raise RuntimeError("Quantity below minimum")

    
    if strategy in ABC_FIXED_RR:

        tp1_ratio = 1.0
        tp1_size_text = size_text
        tp1_size = size
        remaining_size = 0.0

        print("MANAGEMENT MODE: AB_FIXED")
        print("FIXED NET RR:", ABC_FIXED_RR[strategy])

    else:

        tp1_ratio = (
            ORB_TP1_RATIO
            if strategy == "D"
            else TP1_RATIO
        )

        tp1_size_text = round_step(
            size * tp1_ratio,
            spec["size_step"]
        )

        tp1_size = number(tp1_size_text)
        remaining_size = size - tp1_size

        minimum_size = number(spec["min_size"])

        if tp1_size < minimum_size:
            raise RuntimeError(
                "Partial TP quantity below minimum"
            )

        if remaining_size < minimum_size - 1e-8:
            raise RuntimeError(
                "Remaining quantity below minimum"
            )

        if not 0 < tp1_size < size:
            raise RuntimeError(
                "Invalid partial TP quantity"
            )

    
    print("TP1 RATIO:", tp1_ratio)
    print("TP1 SIZE:", tp1_size)
    print("REMAINING SIZE:", remaining_size)

    notional = size * price

    min_notional = max(

        5.0,
        number(spec["min_notional"])
    )

    if notional < min_notional:
        raise RuntimeError("Notional below minimum")

    estimated_loss = size * unit_risk

    if estimated_loss > risk_budget + 1e-8:
        raise RuntimeError("Risk budget exceeded")

    
    execution_identity = str(signal["signal_id"])

    if strategy == "D":

        breakout_time = signal.get("breakout_time")

        if breakout_time is not None:

            execution_identity = (
                f"{symbol}:ORB:"
                f"{direction}:"
                f"{int(breakout_time)}"
            )

    client_oid = "demo-" + hashlib.sha256(
        execution_identity.encode("utf-8")
    ).hexdigest()[:24]

    print("EXECUTION IDENTITY:", execution_identity)


    return {
        "symbol": symbol,
        "coin": symbol.replace("USDT", ""),
        "direction": direction,
        "size": size_text,
        "target_size": tp1_size_text,
        "price": price_text,
        "stop": stop_text,
        "target": target_text,
        "client_oid": client_oid,
        "notional": notional,
        "margin": notional / leverage,
        "estimated_loss": estimated_loss,
        "risk_budget": risk_budget,
        "strategy": strategy,
        "signal_id": signal["signal_id"],
        "net_profit": size * unit_profit,
        "net_rr": net_rr,
        "leverage": leverage
    }


def check_duplicate(order):

    now = int(time.time() * 1000)

    result = demo_get(
        "/api/v2/mix/order/orders-history",
        {
            "symbol": order["symbol"],
            "productType": PRODUCT_TYPE,
            "startTime": str(now - 86400000),
            "endTime": str(now),
            "limit": "100"
        }
    )

    if not isinstance(result, dict):
        raise RuntimeError("Invalid order history")

    if "entrustedList" not in result:
        raise RuntimeError("Missing order history list")

    records = result["entrustedList"] or []

    if not isinstance(records, list):
        raise RuntimeError("Invalid order records")

    if len(records) >= 100:
        raise RuntimeError("History pagination required")

    
    base_oid = order["client_oid"]

    retry_oid = "demo-" + hashlib.sha256(
        (base_oid + ":retry1").encode("utf-8")
    ).hexdigest()[:24]

    if any(r.get("clientOid") == retry_oid for r in records):
        return True

    matches = [
        r for r in records
        if r.get("clientOid") == base_oid
    ]

    if not matches:
        return False

    if len(matches) != 1 or not matches[0].get("orderId"):
        return True

    detail = demo_get(
        "/api/v2/mix/order/detail",
        {
            "symbol": order["symbol"],
            "productType": PRODUCT_TYPE,
            "orderId": str(matches[0]["orderId"])
        }
    )

    if not isinstance(detail, dict):
        return True

    if (
        detail.get("clientOid") != base_oid
        or str(detail.get("orderId")) != str(matches[0]["orderId"])
        or detail.get("symbol") != order["symbol"]
        or detail.get("tradeSide") != "open"
        or detail.get("force") != "fok"
        or detail.get("posSide") != order["direction"].lower()
        or detail.get("state") not in ("cancelled", "canceled")
        or detail.get("baseVolume") in (None, "")
        or number(detail["baseVolume"]) != 0
    ):
        return True

    order["client_oid"] = retry_oid

    print("ZERO FILL RETRY: 1/1")

    return False


def validate_d2_distance(signal, price):

    if (
        signal.get("strategy") != "D"
        or signal.get("variant") != "D2"
    ):
        return True

    try:

        price = number(price)
        atr = number(signal["breakout_atr"])

        if price <= 0 or atr <= 0:
            return False

        direction = signal["direction"]

        if direction == "LONG":

            distance = (
                price - number(signal["orb_high"])
            ) / atr

        elif direction == "SHORT":

            distance = (
                number(signal["orb_low"]) - price
            ) / atr

        else:
            return False

        approved = 0 < distance <= 3.0

        print("D2 ENTRY DISTANCE ATR:", round(distance, 4))
        print("D2 DISTANCE APPROVED:", approved)

        return approved

    except Exception as error:

        print("D2 DISTANCE CHECK FAILED:", str(error))

        return False



def get_execution_atr(signal):

    is_d2 = (
        signal.get("strategy") == "D"
        and signal.get("variant") == "D2"
    )

    atr = number(
        signal["breakout_atr"]
        if is_d2
        else signal["market_atr"]
    )

    if atr <= 0:
        raise RuntimeError("Invalid execution ATR")

    print(
        "EXECUTION ATR SOURCE:",
        "D2 1m ATR" if is_d2 else "MARKET ATR"
    )

    print("EXECUTION ATR:", atr)

    return atr




def revalidate_live_entry(order, signal):

    try:

        snapshot = account_snapshot()
        eligible, reason = check_candidate(signal, snapshot)

        if not eligible:
            print("FRESH ACCOUNT REJECTED:", reason)
            return False

        loss, _ = daily_loss()
        reserved = open_position_risk(snapshot)

        budget = min(
            MAX_RISK,
            number(order["risk_budget"]),
            MAX_DAILY_LOSS - loss - reserved
        )

        if budget <= 0:
            return False

        params = urllib.parse.urlencode({

            "symbol": order["symbol"],
            "productType": PRODUCT_TYPE
        })

        url = (
            "https://api.bitget.com"
            "/api/v2/mix/market/ticker?"
            + params
        )

        with urllib.request.urlopen(
            url,
            timeout=5
        ) as response:

            result = json.load(response)

        if result.get("code") != "00000":
            raise RuntimeError("Ticker request failed")

        matches = [
            item for item in result["data"]
            if item.get("symbol") == order["symbol"]
        ]

        if len(matches) != 1:
            raise RuntimeError("Invalid ticker response")

        ticker = matches[0]

        bid = number(ticker["bidPr"])
        ask = number(ticker["askPr"])

        quote_age = (
            int(time.time() * 1000)
            - int(ticker["ts"])
        )

        executable_price = (
            ask
            if order["direction"] == "LONG"
            else bid
        )

        if not validate_d2_distance(
            signal,
            executable_price
        ):

            print("D2 LIVE DISTANCE REJECTED")

            return False

        if not validate_d2_distance(
            signal,
            order["price"]
        ):

            print("D2 ORDER PRICE REJECTED")

            return False


        atr = get_execution_atr(signal)

        approved, reason = validate_entry(
            direction=order["direction"],
            planned_entry=order["price"],
            stop=order["stop"],
            atr=atr,
            bid=bid,
            ask=ask,
            quote_age_ms=quote_age
        )

        print("===== LIVE ENTRY VALIDATION =====")
        print("SYMBOL:", order["symbol"])
        print("STRATEGY:", order["strategy"])
        print("PLANNED ENTRY:", order["price"])
        print("LIVE BID:", bid)
        print("LIVE ASK:", ask)
        print("STOP:", order["stop"])
        print("ATR:", atr)
        print("QUOTE AGE MS:", quote_age)
        
        print("APPROVED:", approved)
        print("REASON:", reason)

        if not approved:
            return False

        rebuilt = build_order(
            signal,
            snapshot,
            budget,
            live_price=executable_price
        )

        new_price = number(rebuilt["price"])

        if not validate_d2_distance(signal, new_price):
            return False

        limit_bid = min(bid, new_price)
        limit_ask = max(ask, new_price)

        age_now = (
            int(time.time() * 1000)
            - int(ticker["ts"])
        )

        approved, reason = validate_entry(
            direction=order["direction"],
            planned_entry=order["price"],
            stop=rebuilt["stop"],
            atr=atr,
            bid=limit_bid,
            ask=limit_ask,
            quote_age_ms=age_now
        )

        if not approved:
            print("DYNAMIC LIMIT REJECTED:", reason)
            return False

        if order["strategy"] == "D":

            now_ny = datetime.now(
                ZoneInfo("America/New_York")
            )

            minutes = now_ny.hour * 60 + now_ny.minute

            if now_ny.weekday() >= 5 or not 575 <= minutes < 660:
                return False

            if order["direction"] == "LONG":

                if new_price <= number(signal["orb_high"]):
                    return False

            elif new_price >= number(signal["orb_low"]):
                return False

        if not entry_time_allowed():
            return False

        rebuilt["client_oid"] = order["client_oid"]

        print("ORIGINAL ENTRY:", order["price"])
        print("DYNAMIC LIMIT:", rebuilt["price"])
        print("RECALCULATED SIZE:", rebuilt["size"])
        print("RECALCULATED RISK:", rebuilt["estimated_loss"])
        print("RECALCULATED RR:", rebuilt["net_rr"])

        order.update(rebuilt)

        return True


    except Exception as error:

        print(
            "LIVE ENTRY CHECK FAILED:",
            str(error)
        )

        return False
def revalidate_orb_entry(order, signal):

    now = datetime.now(
        ZoneInfo("America/New_York")
    )

    minutes = now.hour * 60 + now.minute

    if now.weekday() >= 5:
        return False

    if not 575 <= minutes < 660:
        return False

    symbol = order["symbol"]
    direction = order["direction"]

    params = urllib.parse.urlencode({
        "symbol": symbol,
        "productType": PRODUCT_TYPE
    })

    url = (
        "https://api.bitget.com"
        "/api/v2/mix/market/ticker?"
        + params
    )

    try:

        with urllib.request.urlopen(
            url,
            timeout=10
        ) as response:

            result = json.load(response)

        if result.get("code") != "00000":
            return False

        data = result.get("data")

        if not isinstance(data, list):
            return False

        matches = [
            item for item in data
            if item.get("symbol") == symbol
        ]

        if len(matches) != 1:
            return False

        ticker = matches[0]

        market_price = number(
            ticker["lastPr"]
        )

        ticker_age = (
            int(time.time() * 1000)
            - int(ticker["ts"])
        )

        if not 0 <= ticker_age <= 10000:
            return False

        stop = number(order["stop"])

        orb_high = number(signal["orb_high"])
        orb_low = number(signal["orb_low"])

        if market_price <= 0:
            return False

        if direction == "LONG":

            valid = (
                market_price > orb_high
                and market_price > stop
            )

        elif direction == "SHORT":

            valid = (
                market_price < orb_low
                and market_price < stop
            )

        else:

            return False

        print("ORB LIVE PRICE:", market_price)
        print("ORB ENTRY REVALIDATED:", valid)

        return valid

    except Exception as error:

        print(
            "ORB PRICE VALIDATION FAILED:",
            str(error)
        )

        return False
def execute_order(order, signal):

    if signal.get("research_only") is True:
        print("RESEARCH SIGNAL - EXECUTION BLOCKED")
        return False

    if signal.get("execution_allowed") is False:
        print("SIGNAL EXECUTION NOT ALLOWED")
        return False

    if (
        signal["strategy"] in ("A", "B", "C")
        and not ABC_EXECUTION_ENABLED
    ):
        print("ABC EXECUTION DISABLED")
        return False

    if MODE != "auto_trade":
        raise RuntimeError("Invalid execution mode")


    if not EXECUTION_ENABLED:
        print("ORDER EXECUTION DISABLED")
        return False

    if check_duplicate(order):
        print("DUPLICATE SIGNAL - SKIPPED")
        return False

    age = (
        int(time.time() * 1000)
        - int(signal["candle_time"])
    )

    max_age = STRATEGY_MAX_AGE[
        signal["strategy"]
    ]

    if age < 0 or age >= max_age:
        print("SIGNAL EXPIRED")
        print("STRATEGY:", signal["strategy"])
        print("SIGNAL AGE:", age)
        return False

    if signal["strategy"] == "D":

        if not revalidate_orb_entry(
            order,
            signal
        ):

            print("ORB ENTRY INVALIDATED")

            return False

    age = (
        int(time.time() * 1000)
        - int(signal["candle_time"])
    )

    if age < 0 or age >= max_age:

        print("SIGNAL EXPIRED BEFORE SUBMISSION")

        return False
    if not revalidate_live_entry(order, signal):

        print("LIVE ENTRY REJECTED")

        return False

    age = (
        int(time.time() * 1000)
        - int(signal["candle_time"])
    )

    if not 0 <= age < max_age:

        print("SIGNAL EXPIRED AFTER LIVE CHECK")

        return False
    print("ORDER SUBMISSION")
    print("ORDER STRATEGY:", signal["strategy"])
    print("SIGNAL ID:", signal["signal_id"])
    print("CLIENT OID:", order["client_oid"])
    print(json.dumps(order, indent=2))

    try:

        order_id = None

        try:

            result = place_order(
                order["symbol"],
                order["direction"],
                order["size"],
                order["price"],
                order["stop"],
                order["target"],
                order["client_oid"]
            )

            if not isinstance(result, dict):
                raise RuntimeError("Invalid order response")

            order_id = result.get("orderId")

            if not order_id:
                raise RuntimeError("Order ID missing")

        except Exception as error:

            print("ORDER SUBMISSION UNCERTAIN:", str(error))

            for attempt in range(5):

                time.sleep(2)

                try:

                    recovered = demo_get(
                        "/api/v2/mix/order/detail",
                        {
                            "symbol": order["symbol"],
                            "productType": PRODUCT_TYPE,
                            "clientOid": order["client_oid"]
                        }
                    )

                    if (
                        isinstance(recovered, dict)
                        and recovered.get("orderId")
                        and recovered.get("clientOid")
                        == order["client_oid"]
                        and recovered.get("symbol")
                        == order["symbol"]
                    ):

                        order_id = recovered["orderId"]

                        print(
                            "ORDER RECOVERED:",
                            order_id
                        )

                        break

                except Exception:

                    print(
                        "ORDER RECOVERY ATTEMPT:",
                        attempt + 1
                    )

            if not order_id:
                raise RuntimeError(
                    "Order status unresolved. "
                    "Manual review required. "
                    "No automatic retry."
                ) from error

        detail = None

        for attempt in range(5):

            time.sleep(2)

            detail = demo_get(
                "/api/v2/mix/order/detail",
                {
                    "symbol": order["symbol"],
                    "productType": PRODUCT_TYPE,
                    "orderId": order_id
                }
            )

            if not isinstance(detail, dict):
                raise RuntimeError("Invalid order detail")

            if detail.get("state") in (
                "filled",
                "cancelled",
                "canceled"
            ):
                break

        print("ORDER DETAIL:", detail)

        state = detail.get("state")

        if state in ("cancelled", "canceled"):

            
            if (
                detail.get("clientOid") != order["client_oid"]
                or str(detail.get("orderId")) != str(order_id)
                or detail.get("symbol") != order["symbol"]
                or detail.get("baseVolume") in (None, "")
                or number(detail["baseVolume"]) != 0
            ):
                raise RuntimeError(
                    "Cancelled order not confirmed zero fill"
                )


            send_telegram(
                "Bitget Demo 未成交\n\n"
                f"币种：{order['symbol']}\n"
                f"数量：{order['size']} {order['coin']}\n"
                f"限价：{order['price']}\n"
                "原因：FOK限价单已取消。\n"
                "本轮结束。仅在后续检测仍有效时允许一次零成交重试。"
            )

            return False

        if state != "filled":
            raise RuntimeError("Uncertain order state")

        actual_size = number(detail["baseVolume"])
        actual_price = number(detail["priceAvg"])

        expected_size = number(order["size"])
        limit_price = number(order["price"])
        stop_price = number(order["stop"])
        target_price = number(order["target"])

        if actual_size <= 0 or actual_price <= 0:
            raise RuntimeError("Invalid fill data")

        if not math.isclose(
            actual_size,
            expected_size,
            rel_tol=0,
            abs_tol=1e-8
        ):
            raise RuntimeError("Unexpected fill size")
        initial_protection_order = dict(order)
        initial_protection_order["target_size"] = 0

        protection = verify_protection(
            initial_protection_order
        )

        if not protection.get("verified"):
            raise RuntimeError(
                "Initial stop protection not verified"
            )

        if order["direction"] == "LONG":

            if actual_price > limit_price + 1e-8:
                raise RuntimeError("Fill exceeds LONG limit")

            valid_prices = (
                stop_price < actual_price < target_price
            )

        elif order["direction"] == "SHORT":

            if actual_price < limit_price - 1e-8:
                raise RuntimeError("Fill below SHORT limit")

            valid_prices = (
                target_price < actual_price < stop_price
            )

        else:
            raise RuntimeError("Invalid direction")

        if not valid_prices:
            raise RuntimeError("Unexpected fill price")
        if not validate_d2_distance(signal, actual_price):
            raise RuntimeError(
                "D2 actual fill outside allowed distance"
            )
        fill_approved, fill_reason = validate_fill(
            direction=order["direction"],
            planned_entry=limit_price,
            fill_price=actual_price,
            stop=stop_price,
            target=target_price,
            quantity=actual_size,
            risk_budget=min(
                MAX_RISK,
                number(order["risk_budget"])
            ),
            atr=get_execution_atr(signal),
            required_rr=STRATEGY_MIN_RR[
                order["strategy"]
            ]
        )

        print("FILL GUARD:", fill_reason)

        if not fill_approved:
            raise RuntimeError(fill_reason)

        actual_notional = actual_size * actual_price

        actual_risk = actual_size * risk_per_unit(
            actual_price,
            stop_price
        )

        actual_net_profit = actual_size * profit_per_unit(
            actual_price,
            target_price
        )

        actual_net_rr = calculate_rr(
            actual_price,
            stop_price,
            target_price,
            order["direction"]
        )

        allowed_risk = min(
            MAX_RISK,
            number(order["risk_budget"])
        )

        if actual_risk > allowed_risk + 1e-8:
            raise RuntimeError(
                f"Filled risk exceeds budget: "
                f"{actual_risk:.4f} > {allowed_risk:.4f}"
            )

        required_rr = STRATEGY_MIN_RR[
            order["strategy"]
        ]

        if actual_net_rr + 1e-9 < required_rr:
            raise RuntimeError(
                f"Filled RR below minimum: "
                f"{actual_net_rr:.4f} < {required_rr:.4f}"
            )
        spec = CONTRACTS[order["symbol"]]

        
        is_ab_fixed = order["strategy"] in ABC_FIXED_RR

        management_mode = (
            "AB_FIXED"
            if is_ab_fixed
            else "ORB_DYNAMIC"
            if order["strategy"] == "D"
            else "ABC_DYNAMIC"
        )

        if is_ab_fixed:

            position_targets = calculate_position_targets(
                actual_price,
                stop_price,
                order["direction"],
                strategy=order["strategy"],
                management_mode="AB_FIXED",
                fixed_rr=ABC_FIXED_RR[order["strategy"]]
            )

        else:

            position_targets = calculate_position_targets(
                actual_price,
                stop_price,
                order["direction"],
                strategy=order["strategy"]
            )

        print("POSITION MANAGEMENT MODE:", management_mode)


        tp1_price_text = round_step(
            position_targets["tp1"],
            spec["price_step"],
            upward=order["direction"] == "LONG"
        )


        if is_ab_fixed:

            fixed_net_rr = calculate_rr(
                actual_price,
                stop_price,
                number(tp1_price_text),
                order["direction"]
            )

            required_fixed_rr = ABC_FIXED_RR[
                order["strategy"]
            ]

            if fixed_net_rr + 1e-8 < required_fixed_rr:
                raise RuntimeError(
                    "AB fixed TP RR below minimum"
                )

            print("AB FIXED TARGET:", tp1_price_text)
            print("AB FIXED NET RR:", fixed_net_rr)

        tp1_size_text = order["target_size"]

        tp1_client_oid = (
            order["client_oid"] + "-tp1"
        )

        state, state_sha = load_state()

        position_key = (
            order["symbol"] + ":" + order["direction"]
        )

        if position_key in state["positions"]:
            raise RuntimeError(
                "Existing position state requires review"
            )

        
        state["positions"][position_key] = {
            "symbol": order["symbol"],
            "direction": order["direction"],
            
            "strategy": order["strategy"],

            "variant": (
                signal.get("variant", "D1")
                if order["strategy"] == "D"
                else order["strategy"]
            ),

            "breakout_time": signal.get(
                "breakout_time"
            ),

            "breakout_score": signal.get(
                "breakout_score"
            ),

            "breakout_strength": signal.get(
                "breakout_strength"
            ),

            "directional_efficiency": signal.get(
                "directional_efficiency"
            ),

            "standardized_momentum": signal.get(
                "standardized_momentum"
            ),

            "breakout_atr": signal.get(
                "breakout_atr"
            ),

            "confirmation_bars": signal.get(
                "confirmation_bars"
            ),

            "volume_ratio": signal.get(
                "volume_ratio"
            ),

            "body_ratio": signal.get(
                "body_ratio"
            ),

            "management_mode": management_mode,

            "full_take_profit": is_ab_fixed,
            "fixed_rr": (
                ABC_FIXED_RR[order["strategy"]]
                if is_ab_fixed
                else None
            ),
            "signal_id": order["signal_id"],

            "entry_order_id": str(order_id),
            "entry_client_oid": order["client_oid"],
            "entry_price": actual_price,
            "initial_size": actual_size,
            "remaining_size": actual_size,
            "initial_stop": stop_price,
            "current_stop": stop_price,
            "initial_risk": actual_risk,
            "tp1_price": number(tp1_price_text),
            "tp1_size": number(tp1_size_text),
            "tp1_client_oid": tp1_client_oid,
            "tp1_order_id": None,
            "tp1_completed": False,
            "breakeven_price": position_targets["breakeven"],
            "breakeven_trigger_price": position_targets["breakeven_trigger"],
            "breakeven_activated": False,
            "trail_start_price": position_targets["trail_start"],
            "trailing_activated": False,
            "status": "TP1_PENDING",
            "opened_at": datetime.now(timezone.utc).isoformat()
        }

        state_sha = save_state(state, state_sha)

        print("INITIAL POSITION STATE SAVED")

        print("TP1 PRICE:", tp1_price_text)
        print("TP1 SIZE:", tp1_size_text)
        print("BREAKEVEN:", position_targets["breakeven"])
        print("TRAIL START:", position_targets["trail_start"])

        
        
        if is_ab_fixed:

            if not math.isclose(
                number(tp1_size_text),
                actual_size,
                rel_tol=0,
                abs_tol=1e-8
            ):
                raise RuntimeError(
                    "AB fixed TP must cover full position"
                )

            partial_tp = place_full_take_profit(
                order["symbol"],
                order["direction"],
                tp1_size_text,
                tp1_price_text,
                tp1_client_oid
            )

            print("AB FIXED FULL TAKE PROFIT SUBMITTED")

        else:

            partial_tp = place_partial_take_profit(
                order["symbol"],
                order["direction"],
                tp1_size_text,
                tp1_price_text,
                tp1_client_oid
            )

            print("DYNAMIC PARTIAL TAKE PROFIT SUBMITTED")


        if not isinstance(partial_tp, dict):
            raise RuntimeError(
                "Invalid partial TP response"
            )

        if not partial_tp.get("orderId"):
            raise RuntimeError(
                "Partial TP order ID missing"
            )

        state["positions"][position_key]["tp1_order_id"] = str(
            partial_tp["orderId"]
        )

        state_sha = save_state(state, state_sha)

        print("TP1 ORDER ID SAVED")

        updated_order = dict(order)
        updated_order["target"] = tp1_price_text
        updated_order["target_size"] = tp1_size_text

        protection = verify_protection(updated_order)

        if not protection.get("verified"):
            raise RuntimeError(
                "Partial TP protection not verified"
            )

        state["positions"][position_key]["stop_order_ids"] = [
            str(order_id)
            for order_id in protection["stop_ids"]
        ]

        state["positions"][position_key]["target_order_ids"] = [
            str(order_id)
            for order_id in protection["target_ids"]
        ]

        state["positions"][position_key]["status"] = "ACTIVE"

        state_sha = save_state(state, state_sha)

        print("PROTECTION ORDER IDS SAVED")
        print("PARTIAL TP VERIFIED")
        print("ACTUAL FILL SIZE:", actual_size)
        print("ACTUAL FILL PRICE:", actual_price)
        print("ACTUAL ESTIMATED RISK:", actual_risk)
        print("ACTUAL ESTIMATED PROFIT:", actual_net_profit)
        print("ACTUAL NET RR:", actual_net_rr)
        tp1_quantity = number(tp1_size_text)

        tp1_price = number(tp1_price_text)

        tp1_profit = tp1_quantity * profit_per_unit(
            actual_price,
            tp1_price
        )

        tp1_percentage = (
            tp1_quantity / actual_size * 100
        )

        tp1_rr = calculate_rr(
            actual_price,
            stop_price,
            tp1_price,
            order["direction"]
        )

        if is_ab_fixed:

            message = (
                "Bitget Demo V3.5 固定止盈开仓成功\n\n"
                f"策略：{order['strategy']}\n"
                f"币种：{order['symbol']}\n"
                f"方向：{order['direction']}\n"
                f"实际成交价：{actual_price}\n"
                f"开仓数量：{actual_size} {order['coin']}\n"
                f"杠杆：{order['leverage']:g}x\n"
                "保证金模式：全仓 Cross\n"
                f"名义仓位：{actual_notional:.2f} U\n\n"
                "===== 风险管理 =====\n"
                f"初始止损：{stop_price}\n"
                f"预计止损风险：{actual_risk:.4f} U\n\n"
                "===== 固定止盈计划 =====\n"
                f"止盈价格：{tp1_price}\n"
                f"净盈亏比：1:{tp1_rr:.2f}\n"
                f"全仓止盈数量：{tp1_quantity}\n"
                "止盈比例：100%\n"
                f"预计净利润：{tp1_profit:.4f} U\n\n"
                "不使用部分止盈。\n"
                "不使用移动保本。\n"
                "不使用追踪止损。\n"
                "最长计划持仓：12小时。\n"
                "保留日内超时平仓规则。\n\n"
                "止盈止损保护订单：已验证\n"
                "账户：模拟盘 Demo\n"
                f"订单编号：{order_id}"
            )

            send_telegram(message)

            print("AB FIXED TRADE VERIFIED")
            print("ACTUAL NET RR:", tp1_rr)
            print("FULL TAKE PROFIT:", tp1_price)

            return True


        message = (
            "Bitget Demo 自动开仓成功\n\n"
            f"策略：{signal['strategy']}\n"
            f"币种：{order['symbol']}\n"
            f"方向：{order['direction']}\n"
            f"实际成交价：{actual_price}\n"
            f"开仓数量：{actual_size} {order['coin']}\n"
            f"杠杆：{order['leverage']:g}x\n"
            "保证金模式：全仓 Cross\n"
            f"名义仓位：{actual_notional:.2f} U\n"
            f"估算初始保证金："
            f"{actual_notional / order['leverage']:.2f} U\n\n"
            "===== 初始风险 =====\n"
            f"初始止损：{stop_price}\n"
            f"预计止损风险：{actual_risk:.2f} U\n\n"
            "===== 第一阶段止盈 =====\n"
            f"TP1价格：{tp1_price}\n"
            f"TP1净盈亏比：1:{tp1_rr:.2f}\n"
            f"平仓比例：{tp1_percentage:.2f}%\n"
            f"平仓数量：{tp1_quantity}\n"
            f"预计部分净利润：{tp1_profit:.2f} U\n\n"
            "===== 动态持仓管理 =====\n"
            f"剩余数量：{actual_size - tp1_quantity:.8f}\n"
            f"理论保本止损：{position_targets['breakeven']:.8f}\n"
            f"3R追踪启动价格：{position_targets['trail_start']:.8f}\n"
            "TP1确认成交后移动保本止损。\n"
            "达到3R后启动结构追踪止损。\n"
            "剩余仓位不设置固定止盈。\n\n"
            "初始保护订单：已查询确认\n"
            "账户：模拟盘 Demo\n"
            f"订单编号：{order_id}"
        )

        
        if order["strategy"] == "D":

            message = (
                "Bitget Demo V3.3 ORB 开仓成功\n\n"
                                f"策略：{signal.get('variant', 'D1')}\n"
                f"币种：{order['symbol']}\n"
                f"方向：{order['direction']}\n"
                f"实际成交价：{actual_price}\n"
                f"开仓数量：{actual_size} {order['coin']}\n"
                f"杠杆：{order['leverage']:g}x\n"
                "保证金模式：全仓 Cross\n\n"
                "===== ORB 关键价位 =====\n"
                f"ORB HIGH：{signal.get('orb_high', 'N/A')}\n"
                f"ORB LOW：{signal.get('orb_low', 'N/A')}\n"
                f"PDH：{signal.get('pdh', 'N/A')}\n"
                f"PDL：{signal.get('pdl', 'N/A')}\n"
                f"假突破次数：{signal.get('false_breakouts', 0)}\n\n"
                "===== 初始风险 =====\n"
                f"初始止损：{stop_price}\n"
                f"预计止损风险：{actual_risk:.2f} U\n\n"
                "===== 动态持仓计划 =====\n"
                f"1.5R触发价：{position_targets['breakeven_trigger']:.8f}\n"
                f"理论保本价：{position_targets['breakeven']:.8f}\n"
                f"2R止盈价：{tp1_price}\n"
                f"部分止盈比例：{tp1_percentage:.2f}%\n"
                f"预计部分净利润：{tp1_profit:.2f} U\n"
                f"3R追踪启动价：{position_targets['trail_start']:.8f}\n"
                "最长计划持仓：90分钟\n\n"
                "初始保护订单：已查询确认\n"
                "账户：模拟盘 Demo\n"
                f"订单编号：{order_id}"
            )

        
        
       
        if signal.get("variant") == "D2":

            message += (
                "\n\n===== D2数学突破数据 =====\n"
                f"综合评分：{signal.get('breakout_score')}/100\n"
                f"突破强度：{signal.get('breakout_strength')} ATR\n"
                f"方向效率：{signal.get('directional_efficiency')}\n"
                f"标准化动量：{signal.get('standardized_momentum')}\n"
                f"确认K线数量：{signal.get('confirmation_bars')}\n"
                f"成交量倍率：{signal.get('volume_ratio')}\n"
                "无需回踩确认"
            )

        send_telegram(message)
        print("TRADE AND PROTECTION VERIFIED")



        return True
    except Exception as error:

        lock_saved = False

        reason = (
            f"{order['symbol']} | "
            f"{order['client_oid']} | "
            f"{type(error).__name__}: {error}"
        )

        for attempt in range(3):

            try:

                lock_state, lock_sha = load_state()

                block_execution(
                    lock_state,
                    lock_sha,
                    reason
                )

                verified_state, _ = load_state()

                if not verified_state["execution_blocked"]:
                    raise RuntimeError(
                        "Execution lock not confirmed"
                    )

                lock_saved = True

                print("PERSISTENT EXECUTION LOCK SAVED")

                break

            except Exception as lock_error:

                print(
                    "LOCK SAVE FAILED:",
                    str(lock_error)
                )

                time.sleep(1)

        lock_status = (
            "持久化熔断已启用。"
            if lock_saved
            else "熔断保存失败，请立即手动暂停自动开仓。"
        )

        send_telegram(
            "Bitget Demo 订单异常警报\n\n"
            f"币种：{order['symbol']}\n"
            f"Client ID：{order['client_oid']}\n"
            f"异常原因：{error}\n"
            f"{lock_status}\n"
            "请检查实际持仓及保护订单。\n"
            "本轮停止，不自动重试。"
        )

        raise
        

def confirm_tp1_fill(record, live_position):

    symbol = record["symbol"]
    direction = record["direction"]

    tp1_order_id = record.get("tp1_order_id")

    if not tp1_order_id:
        raise RuntimeError("Missing TP1 order ID")

    opened_at = datetime.fromisoformat(
        record["opened_at"]
    )

    start_time = int(
        opened_at.timestamp() * 1000
    ) - 60000

    history = get_history_protection_orders(
        symbol,
        start_time
    )

    matches = [
        p for p in history
        if str(p.get("orderId")) == str(tp1_order_id)
    ]

    if not matches:
        return False

    if len(matches) != 1:
        raise RuntimeError("Ambiguous TP1 history")

    plan = matches[0]

    expected_side = (
        "long" if direction == "LONG"
        else "short"
    )

    if (
        str(plan.get("symbol", "")).upper() != symbol
        or plan.get("planType") != "profit_plan"
        or plan.get("posSide") != expected_side
        or plan.get("tradeSide") != "close"
    ):
        raise RuntimeError("TP1 identity mismatch")

    status = plan.get("planStatus")

    if status in ("cancelled", "fail_execute"):
        raise RuntimeError(
            "TP1 cancelled or execution failed"
        )

    if status != "executed":
        return False

    execution_id = plan.get("executeOrderId")

    if not execution_id:
        return False

    detail = demo_get(
        "/api/v2/mix/order/detail",
        {
            "symbol": symbol,
            "productType": PRODUCT_TYPE,
            "orderId": str(execution_id)
        }
    )

    if not isinstance(detail, dict):
        raise RuntimeError("Invalid TP1 execution detail")

    if (
        str(detail.get("orderId")) != str(execution_id)
        or str(detail.get("symbol", "")).upper() != symbol
        or detail.get("posSide") != expected_side
        or detail.get("tradeSide") != "close"
    ):
        raise RuntimeError("TP1 execution identity mismatch")

    if detail.get("state") != "filled":
        return False

    filled_size = number(detail["baseVolume"])
    filled_price = number(detail["priceAvg"])

    expected_size = number(record["tp1_size"])

    if filled_price <= 0 or filled_size <= 0:
        raise RuntimeError("Invalid TP1 fill")

    if not math.isclose(
        filled_size,
        expected_size,
        rel_tol=0,
        abs_tol=1e-8
    ):
        raise RuntimeError("Unexpected TP1 fill size")

    expected_remaining = (
        number(record["initial_size"])
        - filled_size
    )

    if (
        live_position.get("symbol") != symbol
        or live_position.get("holdSide") != expected_side
    ):
        raise RuntimeError("Remaining position mismatch")

    actual_remaining = number(
        live_position["total"]
    )

    if not math.isclose(
        actual_remaining,
        expected_remaining,
        rel_tol=0,
        abs_tol=1e-8
    ):
        raise RuntimeError(
            "Unexpected remaining position size"
        )

    print("TP1 FILL CONFIRMED")
    print("TP1 FILLED SIZE:", filled_size)
    print("TP1 FILLED PRICE:", filled_price)
    print("REMAINING SIZE:", actual_remaining)

    return True
def activate_breakeven(record, live_position):

    if MODE != "auto_trade" or not EXECUTION_ENABLED:
        raise RuntimeError("Stop modification disabled")

    if record.get("breakeven_activated"):
        return False

    symbol = record["symbol"]
    direction = record["direction"]
    strategy = record["strategy"]

    if direction not in ("LONG", "SHORT"):
        raise RuntimeError("Invalid direction")

    side = "long" if direction == "LONG" else "short"

    if (
        live_position.get("symbol") != symbol
        or live_position.get("holdSide") != side
    ):
        raise RuntimeError("Position identity mismatch")

    remaining_size = number(
        live_position["total"]
    )

    market_price = number(
        live_position["markPrice"]
    )

    if remaining_size <= 0 or market_price <= 0:
        raise RuntimeError("Invalid position data")

    tp1_completed = record.get(
        "tp1_completed", False
    )

    if not tp1_completed:

        tp1_completed = confirm_tp1_fill(
            record,
            live_position
        )

    if strategy == "D":

        trigger_price = number(
            record["breakeven_trigger_price"]
        )

        reached = price_reached(
            direction,
            market_price,
            trigger_price
        )

        if not reached and not tp1_completed:
            return False

    else:

        if not tp1_completed:
            return False

    expected_size = number(
        record["initial_size"]
    )

    if tp1_completed:
        expected_size -= number(
            record["tp1_size"]
        )

    if not math.isclose(
        remaining_size,
        expected_size,
        rel_tol=0,
        abs_tol=1e-8
    ):
        raise RuntimeError(
            "Unexpected position size"
        )

    spec = CONTRACTS[symbol]

    new_stop_text = round_step(
        record["breakeven_price"],
        spec["price_step"],
        upward=direction == "LONG"
    )

    new_stop = number(new_stop_text)
    old_stop = number(record["current_stop"])

    if direction == "LONG":

        if not old_stop < new_stop < market_price:
            return False

    else:

        if not market_price < new_stop < old_stop:
            return False

    plans = get_protection_orders(symbol)

    stop_ids = record.get(
        "stop_order_ids", []
    )

    stops = [
        p for p in plans
        if p.get("symbol") == symbol
        and p.get("holdSide") == side
        and p.get("planStatus") == "live"
        and p.get("tradeSide") == "close"
        and p.get("planType") in (
            "loss_plan", "pos_loss"
        )
    ]

    if len(stops) != 1:
        raise RuntimeError(
            "Unique stop order not confirmed"
        )

    stop = stops[0]

    stop_id = str(
        stop.get("orderId", "")
    )

    if not stop_id or stop_id not in stop_ids:
        raise RuntimeError(
            "Stop order ID mismatch"
        )

    if stop.get("triggerType") != "fill_price":
        raise RuntimeError(
            "Unexpected stop trigger type"
        )

    if not math.isclose(
        number(stop["triggerPrice"]),
        old_stop,
        rel_tol=0,
        abs_tol=1e-8
    ):
        raise RuntimeError(
            "Current stop price mismatch"
        )

    stop_plan_type = stop.get("planType")

    if stop_plan_type not in (
        "loss_plan", "pos_loss"
    ):
        raise RuntimeError(
            "Unsupported stop plan type"
        )

    result = modify_stop_loss(
        symbol,
        direction,
        stop_id,
        old_stop,
        new_stop_text,
        remaining_size,
        stop_plan_type
    )

    if not isinstance(result, dict):
        raise RuntimeError(
            "Invalid breakeven modification response"
        )

    target_size = (
        0.0
        if tp1_completed
        else number(record["tp1_size"])
    )

    expected = {
        "symbol": symbol,
        "direction": direction,
        "size": str(remaining_size),
        "stop": new_stop_text,
        "target": str(record["tp1_price"]),
        "target_size": str(target_size)
    }

    protection = verify_protection(expected)

    if not protection.get("verified"):
        raise RuntimeError(
            "Breakeven protection not verified"
        )

    record["remaining_size"] = remaining_size
    record["current_stop"] = new_stop
    record["tp1_completed"] = tp1_completed
    record["breakeven_activated"] = True

    record["stop_order_ids"] = [
        str(order_id)
        for order_id in protection["stop_ids"]
    ]

    record["target_order_ids"] = [
        str(order_id)
        for order_id in protection["target_ids"]
    ]

    record["status"] = "BREAKEVEN"

    current_r = calculate_current_r(
        number(record["entry_price"]),
        number(record["initial_stop"]),
        market_price,
        direction
    )

    print("BREAKEVEN ACTIVATED")
    print("STRATEGY:", strategy)
    print("CURRENT R:", round(current_r, 4))
    print("OLD STOP:", old_stop)
    print("NEW STOP:", new_stop)
    print("TP1 COMPLETED:", tp1_completed)
    print("REMAINING SIZE:", remaining_size)

    send_telegram(
        "Bitget Demo 保本止损已激活\n\n"
        f"策略：{strategy}\n"
        f"币种：{symbol}\n"
        f"方向：{direction}\n"
        f"当前净R值：{current_r:.2f}R\n"
        f"原止损：{old_stop}\n"
        f"新止损：{new_stop}\n"
        f"剩余数量：{remaining_size}\n"
        f"TP1已成交：{tp1_completed}\n"
        "保护订单已重新验证。"
    )

    return True
def sync_tp1_fill(record, live_position):

    if MODE != "auto_trade" or not EXECUTION_ENABLED:
        raise RuntimeError("Position management disabled")

    if record.get("tp1_completed"):
        return False

    if not confirm_tp1_fill(record, live_position):
        return False

    remaining_size = number(live_position["total"])

    expected_remaining = (
        number(record["initial_size"])
        - number(record["tp1_size"])
    )

    if remaining_size <= 0:
        raise RuntimeError("Invalid remaining size")

    if not math.isclose(
        remaining_size,
        expected_remaining,
        rel_tol=0,
        abs_tol=1e-8
    ):
        raise RuntimeError("TP1 remaining size mismatch")

    expected = {
        "symbol": record["symbol"],
        "direction": record["direction"],
        "size": str(remaining_size),
        "stop": str(record["current_stop"]),
        "target_size": 0
    }

    protection = verify_protection(expected)

    if not protection.get("verified"):
        raise RuntimeError("TP1 protection not verified")

    actual_ids = {
        str(x) for x in protection["stop_ids"]
    }

    saved_ids = {
        str(x) for x in record["stop_order_ids"]
    }

    if actual_ids != saved_ids:
        raise RuntimeError("Stop identity mismatch")

    record["remaining_size"] = remaining_size
    record["tp1_completed"] = True
    record["target_order_ids"] = []

    record["status"] = (
        "BREAKEVEN"
        if record.get("breakeven_activated")
        else "ACTIVE"
    )

    print("TP1 SYNCHRONIZED")
    print("SYMBOL:", record["symbol"])
    print("REMAINING SIZE:", remaining_size)

    send_telegram(
        "Bitget Demo TP1 部分止盈已成交\n\n"
        f"币种：{record['symbol']}\n"
        f"方向：{record['direction']}\n"
        f"剩余仓位：{remaining_size}\n"
        "剩余保护订单已验证。"
    )

    return True
def update_trailing_stop(record, live_position):
    if MODE != "auto_trade" or not EXECUTION_ENABLED:
        raise RuntimeError("Stop modification disabled")

    if not record.get("tp1_completed"):
        return False


  

    if not record.get("breakeven_activated"):
        return False

    symbol = record["symbol"]
    direction = record["direction"]

    if direction not in ("LONG", "SHORT"):
        raise RuntimeError("Invalid direction")

    is_long = direction == "LONG"
    side = "long" if is_long else "short"

    if (
        live_position.get("symbol") != symbol
        or live_position.get("holdSide") != side
    ):
        raise RuntimeError("Position identity mismatch")

    market_price = number(
        live_position["markPrice"]
    )

    remaining_size = number(
        live_position["total"]
    )

    if remaining_size <= 0 or market_price <= 0:
        raise RuntimeError("Invalid position data")

    if not math.isclose(
        remaining_size,
        number(record["remaining_size"]),
        rel_tol=0,
        abs_tol=1e-8
    ):
        raise RuntimeError("Position size mismatch")

    trail_start = number(
        record["trail_start_price"]
    )

    if not record.get("trailing_activated"):

        reached = (
            market_price >= trail_start
            if is_long
            else market_price <= trail_start
        )

        if not reached:
            return False

        record["trailing_activated"] = True
        record["status"] = "TRAILING"

        print("TRAILING ACTIVATED:", symbol)

        return True

    if record["strategy"] == "D":

        candles = get_multi_candles(
            symbol,
            "1m"
        )

        candle_interval = 60000

    else:

        candles = get_candles(symbol)

        candle_interval = 900000

    now = int(time.time() * 1000)

    candles = [
        c for c in candles
        if c["time"] + candle_interval <= now
    ]

    if len(candles) < 30:
        return False

    atr = calculate_atr(candles)

    levels = find_structure_levels(candles)

    if is_long:

        valid_levels = [
            level for level in levels["support"]
            if level < market_price
        ]

        if not valid_levels:
            return False

        structure_level = max(valid_levels)

    else:

        valid_levels = [
            level for level in levels["resistance"]
            if level > market_price
        ]

        if not valid_levels:
            return False

        structure_level = min(valid_levels)

    old_stop = number(record["current_stop"])

    candidate = calculate_trailing_stop(
        direction,
        old_stop,
        structure_level,
        atr,
        market_price
    )

    spec = CONTRACTS[symbol]

    new_stop_text = round_step(
        candidate,
        spec["price_step"],
        upward=not is_long
    )

    new_stop = number(new_stop_text)

    if is_long:
        if not old_stop < new_stop < market_price:
            return False

    else:
        if not market_price < new_stop < old_stop:
            return False

    plans = get_protection_orders(symbol)

    stops = [
        p for p in plans
        if p.get("symbol") == symbol
        and p.get("holdSide") == side
        and p.get("planStatus") == "live"
        and p.get("tradeSide") == "close"
        and p.get("planType") in (
            "loss_plan", "pos_loss"
        )
    ]

    if len(stops) != 1:
        raise RuntimeError(
            "Unique trailing stop not confirmed"
        )

    stop = stops[0]

    stop_id = str(stop.get("orderId", ""))

    if stop_id not in record.get("stop_order_ids", []):
        raise RuntimeError("Stop ID mismatch")

    stop_plan_type = stop.get("planType")

    if stop_plan_type not in ("loss_plan", "pos_loss"):
        raise RuntimeError(
            "Unsupported stop plan type"
        )
    if stop.get("triggerType") != "fill_price":
        raise RuntimeError("Unexpected trigger type")

    if not math.isclose(
        number(stop["triggerPrice"]),
        old_stop,
        rel_tol=0,
        abs_tol=1e-8
    ):
        raise RuntimeError("Current stop mismatch")

    result = modify_stop_loss(
        symbol,
        direction,
        stop_id,
        old_stop,
        new_stop_text,
        remaining_size,
        stop_plan_type
    )

    if not isinstance(result, dict):
        raise RuntimeError(
            "Invalid trailing modification response"
        )

    expected = {
        "symbol": symbol,
        "direction": direction,
        "size": str(remaining_size),
        "stop": new_stop_text,
        "target_size": 0
    }

    protection = verify_protection(expected)

    if not protection.get("verified"):
        raise RuntimeError(
            "Trailing protection not verified"
        )

    record["current_stop"] = new_stop

    record["stop_order_ids"] = [
        str(order_id)
        for order_id in protection["stop_ids"]
    ]

    record["status"] = "TRAILING"

    print("TRAILING STOP UPDATED")
    print("SYMBOL:", symbol)
    print("STRUCTURE LEVEL:", structure_level)
    print("ATR:", atr)
    print("OLD STOP:", old_stop)
    print("NEW STOP:", new_stop)

    return True
def confirm_position_closed(record):

    symbol = record["symbol"]
    direction = record["direction"]

    if symbol not in SYMBOLS:
        raise RuntimeError("Invalid closed position symbol")

    if direction not in ("LONG", "SHORT"):
        raise RuntimeError("Invalid closed position direction")

    side = "long" if direction == "LONG" else "short"

    opened_at = datetime.fromisoformat(
        record["opened_at"]
    )

    opened_ms = int(
        opened_at.timestamp() * 1000
    )

    now_ms = int(time.time() * 1000)

    result = get_history_positions(
        opened_ms - 60000,
        now_ms
    )

    if not isinstance(result, dict):
        raise RuntimeError("Invalid closed position history")

    history = result.get("list")

    if not isinstance(history, list):
        raise RuntimeError("Missing closed position history")

    if len(history) >= 100:
        raise RuntimeError("History pagination required")

    matches = []

    for item in history:

        if item.get("symbol") != symbol:
            continue

        if item.get("holdSide") != side:
            continue

        created = number(item.get("ctime") or 0)
        updated = number(item.get("utime") or 0)

        if abs(created - opened_ms) > 60000:
            continue

        if updated < opened_ms:
            continue

        open_size = number(item.get("openTotalPos") or 0)
        close_size = number(item.get("closeTotalPos") or 0)

        initial_size = number(record["initial_size"])

        if not math.isclose(
            open_size,
            initial_size,
            rel_tol=0,
            abs_tol=1e-8
        ):
            continue

        if not math.isclose(
            close_size,
            initial_size,
            rel_tol=0,
            abs_tol=1e-8
        ):
            continue

        history_entry = number(
            item.get("openAvgPrice") or 0
        )

        saved_entry = number(
            record["entry_price"]
        )

        if history_entry <= 0 or saved_entry <= 0:
            continue

        price_step = number(
            CONTRACTS[symbol]["price_step"]
        )

        if not math.isclose(
            history_entry,
            saved_entry,
            rel_tol=0,
            abs_tol=price_step
        ):
            continue

        matches.append(item)

    if len(matches) != 1:
        raise RuntimeError(
            "Closed position history not uniquely confirmed"
        )

    closed = matches[0]

    net_profit = number(closed["netProfit"])

    fresh_snapshot = account_snapshot()

    if any(
        p["symbol"] == symbol
        for p in fresh_snapshot["positions"]
    ):
        raise RuntimeError(
            "Position still exists"
        )

    if fresh_snapshot["pending"]:
        raise RuntimeError(
            "Pending orders require review"
        )

    if get_protection_orders(symbol):
        raise RuntimeError(
            "Residual protection orders"
        )

    print("POSITION CLOSURE CONFIRMED:", symbol)
    
    if record.get("strategy") == "D":

        initial_risk = number(
            record["initial_risk"]
        )

        trade_result = {
            "strategy": "D",
            "variant": record.get("variant", "D1"),
            "symbol": record["symbol"],
            "direction": record["direction"],
            "signal_id": record.get("signal_id"),
            "entry_order_id": record.get("entry_order_id"),
            "opened_at": record.get("opened_at"),
            "closed_at": datetime.now(
                timezone.utc
            ).isoformat(),
            "entry_price": record["entry_price"],
            "initial_risk": initial_risk,
            "net_profit": net_profit,
            "net_r": (
                net_profit / initial_risk
                if initial_risk > 0
                else None
            ),
            "result": (
                "WIN"
                if net_profit > 0
                else "LOSS"
                if net_profit < 0
                else "BREAKEVEN"
            ),
            "breakout_score": record.get("breakout_score"),
            "breakout_strength": record.get("breakout_strength"),
            "directional_efficiency": record.get("directional_efficiency"),
            "standardized_momentum": record.get("standardized_momentum"),
            "confirmation_bars": record.get("confirmation_bars"),
            "volume_ratio": record.get("volume_ratio"),
            "body_ratio": record.get("body_ratio")
        }

        print(
            "ORB_TRADE_RESULT:",
            json.dumps(trade_result)
        )


    print("CLOSED NET PROFIT:", net_profit)

    return net_profit

# =========================
# V3.2 INTRADAY TIME CONTROL
# =========================

BERLIN_TZ = ZoneInfo("Europe/Berlin")

MAX_HOLD_MINUTES = {
    "A": 720,
    "B": 720,
    "C": 720,
    "D": 90
}

ENTRY_CUTOFF_MINUTE = 23 * 60
EXIT_CUTOFF_MINUTE = 23 * 60 + 30


def entry_time_allowed():

    now = datetime.now(BERLIN_TZ)

    minutes = now.hour * 60 + now.minute

    return minutes < ENTRY_CUTOFF_MINUTE


def evaluate_time_exit(record):

    now = datetime.now(timezone.utc)

    opened = datetime.fromisoformat(
        record["opened_at"]
    )

    if opened.tzinfo is None:
        raise RuntimeError("Missing position timezone")

    elapsed = (
        now - opened
    ).total_seconds() / 60

    if elapsed < 0:
        raise RuntimeError("Invalid position age")

    strategy = record["strategy"]

    if strategy not in MAX_HOLD_MINUTES:
        raise RuntimeError("Unknown strategy")

    limit = MAX_HOLD_MINUTES[strategy]

    local_now = now.astimezone(BERLIN_TZ)
    local_open = opened.astimezone(BERLIN_TZ)

    minutes = (
        local_now.hour * 60
        + local_now.minute
    )

    print("HOLD MINUTES:", round(elapsed, 2))
    print("MAX HOLD MINUTES:", limit)

    if local_now.date() != local_open.date():
        return "OVERNIGHT POSITION"

    if minutes >= EXIT_CUTOFF_MINUTE:
        return "DAILY CUTOFF"

    if elapsed >= limit:
        return "MAX HOLD TIME REACHED"

    return None



def manage_positions(snapshot):

    state, state_sha = load_state()

    records = state["positions"]

    live_positions = {}

    for position in snapshot["positions"]:

        symbol = position["symbol"]
        side = position["holdSide"]

        if side not in ("long", "short"):
            raise RuntimeError("Invalid position side")

        direction = (
            "LONG" if side == "long"
            else "SHORT"
        )

        key = symbol + ":" + direction

        if key in live_positions:
            raise RuntimeError("Duplicate live position")

        live_positions[key] = position

    print("===== POSITION MANAGEMENT =====")
    print("SAVED POSITIONS:", len(records))
    print("LIVE POSITIONS:", len(live_positions))

    for key in live_positions:

        if key not in records:
            raise RuntimeError(
                f"Unmanaged live position: {key}"
            )

    for key, record in list(records.items()):

        symbol = record["symbol"]

        if key != symbol + ":" + record["direction"]:
            raise RuntimeError("Invalid position state key")

        live_position = live_positions.get(key)

        if live_position is None:

            if record.get("status") not in (
                "ACTIVE",
                "BREAKEVEN",
                "TRAILING"
            ):
                raise RuntimeError(
                    f"Unresolved closed position: {key}"
                )

            net_profit = confirm_position_closed(
                record
            )

            if not EXECUTION_ENABLED:

                print(
                    "CLOSED POSITION VERIFIED - READ ONLY:",
                    key
                )

                continue

            del records[key]

            state_sha = save_state(
                state,
                state_sha
            )

            print("CLOSED POSITION STATE REMOVED:", key)

            send_telegram(
                "Bitget Demo 持仓已全部平仓\n\n"
                f"策略：{record['strategy']}\n"
                f"币种：{symbol}\n"
                f"方向：{record['direction']}\n"
                f"开仓价格：{record['entry_price']}\n"
                f"初始数量：{record['initial_size']}\n"
                f"实际净收益：{net_profit:+.4f} U\n"
                f"初始预计风险：{record['initial_risk']:.4f} U\n"
                "剩余持仓：0\n"
                "残留保护订单：0\n"
                "持仓状态：已清理\n"
                "账户：模拟盘 Demo"
            )

            continue
        if record.get("status") not in (
            "ACTIVE",
            "BREAKEVEN",
            "TRAILING"
        ):
            raise RuntimeError(
                f"Unresolved position state: {key}"
            )

        if not EXECUTION_ENABLED:

            print("POSITION MANAGEMENT READ ONLY:", key)

            continue

       
        
        if MODE != "auto_trade":
            continue

        exit_reason = evaluate_time_exit(record)

        if exit_reason:

            print("TIME EXIT REQUIRED:", exit_reason)

            try:

                close_position_market(
                    symbol,
                    record["direction"],
                    live_position["total"]
                )

                send_telegram(
                    "Bitget Demo 超时平仓\n\n"
                    f"策略：{record['strategy']}\n"
                    f"币种：{symbol}\n"
                    f"方向：{record['direction']}\n"
                    f"原因：{exit_reason}\n"
                    "持仓已查询确认关闭。\n"
                    "等待收益及保护订单核验。"
                )

            except Exception:

                send_telegram(
                    "Bitget Demo 超时平仓异常\n\n"
                    f"币种：{symbol}\n"
                    f"方向：{record['direction']}\n"
                    "请立即检查持仓及保护订单。"
                )

                raise

            # Stop this scan until closure is reconciled.
            raise RuntimeError(
                "Time exit requires closure reconciliation"
            )

        
        if record.get("management_mode") == "AB_FIXED":

            if record["strategy"] not in ABC_FIXED_RR:
                raise RuntimeError(
                    "Invalid AB fixed management strategy"
                )

            if record.get("status") != "ACTIVE":
                raise RuntimeError(
                    "Invalid AB fixed position status"
                )

            if record.get("full_take_profit") is not True:
                raise RuntimeError(
                    "Missing full take profit mode"
                )

            live_size = number(live_position["total"])
            initial_size = number(record["initial_size"])
            target_size = number(record["tp1_size"])

            if not math.isclose(
                live_size,
                initial_size,
                rel_tol=0,
                abs_tol=1e-8
            ):
                raise RuntimeError(
                    "AB fixed position size mismatch"
                )

            if not math.isclose(
                target_size,
                live_size,
                rel_tol=0,
                abs_tol=1e-8
            ):
                raise RuntimeError(
                    "AB fixed TP coverage mismatch"
                )

            protection = verify_protection({
                "symbol": symbol,
                "direction": record["direction"],
                "size": str(live_size),
                "stop": str(record["current_stop"]),
                "target": str(record["tp1_price"]),
                "target_size": str(target_size)
            })

            if not protection.get("verified"):
                raise RuntimeError(
                    "AB fixed protection not verified"
                )

            for field, saved_field in (
                ("stop_ids", "stop_order_ids"),
                ("target_ids", "target_order_ids")
            ):

                actual_ids = {
                    str(x) for x in protection[field]
                }

                saved_ids = {
                    str(x) for x in record[saved_field]
                }

                if not actual_ids or actual_ids != saved_ids:
                    raise RuntimeError(
                        "AB fixed protection identity mismatch"
                    )

            print("===== AB FIXED MANAGEMENT =====")
            print("SYMBOL:", symbol)
            print("STRATEGY:", record["strategy"])
            print("FIXED RR:", record["fixed_rr"])
            print("STOP:", record["current_stop"])
            print("FULL TP:", record["tp1_price"])
            print("PROTECTION VERIFIED")
            print("NO BREAKEVEN OR TRAILING STOP")

            continue

        print("DYNAMIC POSITION MANAGEMENT")
        print("SYMBOL:", symbol)
        print("STRATEGY:", record["strategy"])


        if not record.get("tp1_completed"):

            changed = sync_tp1_fill(
                record,
                live_position
            )

            if changed:

                state_sha = save_state(
                    state,
                    state_sha
                )

                print("TP1 STATE SAVED:", key)

        if not record.get("breakeven_activated"):

            changed = activate_breakeven(
                record,
                live_position
            )

            if changed:

                state_sha = save_state(
                    state,
                    state_sha
                )

                print("BREAKEVEN STATE SAVED:", key)

        if (
            record.get("tp1_completed")
            and record.get("breakeven_activated")
        ):

            old_stop = record["current_stop"]

            changed = update_trailing_stop(
                record,
                live_position
            )

            if changed:

                state_sha = save_state(
                    state,
                    state_sha
                )

                print("TRAILING STATE SAVED:", key)

                send_telegram(
                    "Bitget Demo 追踪止损状态更新\n\n"
                    f"策略：{record['strategy']}\n"
                    f"币种：{symbol}\n"
                    f"方向：{record['direction']}\n"
                    f"原止损：{old_stop}\n"
                    f"当前止损：{record['current_stop']}\n"
                    f"状态：{record['status']}"
                )


def scan_market():

    if not EXECUTION_ENABLED:
        print("NEW ENTRY DISABLED")
        return

    state, _ = load_state()

    if state["execution_blocked"]:

        print("PERSISTENT EXECUTION LOCK ACTIVE")
        print("BLOCK REASON:", state["block_reason"])

        return

    snapshot = account_snapshot()
    if snapshot["pending"]:
        print("PENDING ORDERS - BLOCKED")
        return

    realized_loss, _ = daily_loss()
    reserved_risk = open_position_risk(snapshot)

    remaining = (
        MAX_DAILY_LOSS
        - realized_loss
        - reserved_risk
    )

    print("REALIZED LOSS:", realized_loss)
    print("OPEN RISK:", reserved_risk)
    print("REMAINING RISK:", remaining)

    if remaining <= 0:
        print("DAILY RISK LIMIT REACHED")
        return

    candidates = []

    for symbol in SYMBOLS:

        candles = get_candles(symbol)
        signal = analyze_signal(symbol, candles)

        if signal is None:
            print(symbol, "NO SIGNAL")
            continue

        approved, reason = check_candidate(
            signal,
            snapshot
        )

        print(symbol, approved, reason)

        if approved:
            candidates.append(signal)

    priority = {
        "D": 0,
        "A": 1,
        "B": 2,
        "C": 3
    }

    candidates.sort(
        key=lambda s: priority.get(s["strategy"], 99)
    )

    if not candidates:
        print("NO ELIGIBLE CANDIDATES")
        return

    for signal in candidates:

        snapshot = account_snapshot()

        approved, reason = check_candidate(
            signal,
            snapshot
        )

        if not approved:
            print("SKIPPED:", reason)
            continue

        realized_loss, _ = daily_loss()
        reserved_risk = open_position_risk(snapshot)

        remaining = (
            MAX_DAILY_LOSS
            - realized_loss
            - reserved_risk
        )

        risk_budget = min(MAX_RISK, remaining)

        if risk_budget <= 0:
            print("NO REMAINING RISK BUDGET")
            return

        try:

            order = build_order(
                signal,
                snapshot,
                risk_budget
            )

        except RuntimeError as error:

            print(
                "ORDER SKIPPED:",
                signal["symbol"],
                "STRATEGY:", signal["strategy"],
                "REASON:", str(error)
            )

            send_telegram(
                "Bitget Demo 未开仓\n\n"
                f"币种：{signal['symbol']}\n"
                f"原因：{error}"
            )

            continue

        if not entry_time_allowed():

            print("DAILY ENTRY CUTOFF - BLOCKED")

            return

        execute_order(order, signal)

        # 每轮最多尝试一笔订单。
        # 下一轮重新检查账户及风险。
        return

    print("NO EXECUTABLE ORDERS")


def report(snapshot):

    loss, net_profit = daily_loss()
    equity = snapshot["equity"]

    difference = equity - CAPITAL
    percentage = difference / CAPITAL * 100

    message = (
        "Bitget Demo 账户报告\n\n"
        f"初始本金：{CAPITAL:.2f} U\n"
        f"当前权益：{equity:.2f} U\n"
        f"可用余额：{snapshot['available']:.2f} U\n"
        f"权益变化：{difference:+.2f} U\n"
        f"收益率：{percentage:+.2f}%\n"
        f"今日已平仓净收益：{net_profit:+.2f} U\n"
        f"今日累计亏损：{loss:.2f} U\n"
        f"当前持仓：{len(snapshot['positions'])}\n"
        f"普通挂单：{len(snapshot['pending'])}\n\n"
        "每日统计按UTC零点重置。"
    )

    print(message)
    send_telegram(message)


def main():


    global CONTRACTS

    if MODE not in ("check", "auto_trade", "report"):
        raise RuntimeError("Invalid trader mode")

    CONTRACTS = fetch_contracts()

    print("DYNAMIC CONTRACTS LOADED")

    for symbol, spec in CONTRACTS.items():
        print("CONTRACT:", symbol)
        print(json.dumps(spec, indent=2))

    print("MODE: DEMO ONLY")
    print("STRATEGY VERSION:", VERSION)
    print("TRADER MODE:", MODE)
    print("ORDER EXECUTION:", EXECUTION_ENABLED)
    print("CAPITAL:", CAPITAL)
    print("MAX RISK:", MAX_RISK)
    print("MAX DAILY LOSS:", MAX_DAILY_LOSS)
    print("MAX POSITIONS:", MAX_POSITIONS)
    print("MAX LEVERAGE:", MAX_LEVERAGE)

    snapshot = account_snapshot()

    print("EQUITY:", snapshot["equity"])
    print("AVAILABLE:", snapshot["available"])
    print("POSITIONS:", len(snapshot["positions"]))
    print("PENDING:", len(snapshot["pending"]))

    if MODE == "check":

        loss, net_profit = daily_loss()
        reserved = open_position_risk(snapshot)

        print("DAILY LOSS:", loss)
        print("DAILY NET PROFIT:", net_profit)
        print("OPEN RISK:", reserved)
        print("ACCOUNT CHECK PASSED")
        print("No orders were placed.")

    elif MODE == "auto_trade":

        manage_positions(snapshot)

        scan_market()
    elif MODE == "report":

        report(snapshot)


if __name__ == "__main__":

    try:
        main()

    except Exception:

        send_telegram(
            "Bitget Demo Trader 运行异常。\n"
            "本轮停止交易，请检查GitHub日志。"
        )

        raise
