
import os
import json
import math
import urllib.parse
import urllib.request

from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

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
    build_risk_plan
)

from orb_strategy import (
    RETEST_TOLERANCE,
    previous_session_levels,
    opening_range,
    detect_setup,
    build_orb_plan
)

from market_space import apply_market_filter


# =========================
# STRATEGY SETTINGS
# =========================

VERSION = "3.3"

SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]

BASE_URL = "https://api.bitget.com/api/v2/mix/market/candles"

CAPITAL = 145.0
MAX_RISK = 5.0
MAX_DAILY_LOSS = 10.0
MAX_POSITIONS = 3
MAX_LEVERAGE = 100

VOLUME_RATIO = 1.2

COMPRESSION_THRESHOLD = 0.003
COMPRESSION_BARS = 5
COMPRESSION_LOOKBACK = 20

CANDLE_MS = 900000

NY_TZ = ZoneInfo("America/New_York")
DE_TZ = ZoneInfo("Europe/Berlin")

ORB_RETEST_TOLERANCE = RETEST_TOLERANCE
ORB_SIGNAL_MAX_AGE_MS = 120000

ORB_STATUS = {}


# =========================
# TIME
# =========================

def current_ms():

    return int(
        datetime.now(timezone.utc).timestamp() * 1000
    )


# =========================
# EMA
# =========================

def ema(values, period):

    if len(values) < period:
        raise RuntimeError("Not enough EMA data")

    result = []
    multiplier = 2 / (period + 1)

    current = sum(values[:period]) / period

    for i, value in enumerate(values):

        if i < period - 1:
            result.append(None)

        elif i == period - 1:
            result.append(current)

        else:

            current = (
                value * multiplier
                + current * (1 - multiplier)
            )

            result.append(current)

    return result


# =========================
# MARKET DATA REQUEST
# =========================

def request_candles(params):

    url = BASE_URL + "?" + urllib.parse.urlencode(
        params
    )

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "BitgetSignalMonitor/3.3"
        }
    )

    with urllib.request.urlopen(
        request,
        timeout=20
    ) as response:

        result = json.load(response)

    if result.get("code") != "00000":

        raise RuntimeError(
            "Bitget market API error: "
            + str(result.get("msg", "Unknown"))
        )

    return result.get("data") or []


# =========================
# CANDLE VALIDATION
# =========================

def parse_candle(row):

    candle = {
        "time": int(row[0]),
        "open": float(row[1]),
        "high": float(row[2]),
        "low": float(row[3]),
        "close": float(row[4]),
        "volume": float(row[5])
    }

    if not all(
        math.isfinite(v)
        for k, v in candle.items()
        if k != "time"
    ):

        raise RuntimeError("Invalid market data")

    if not (
        0 < candle["low"]
        <= candle["open"]
        <= candle["high"]
        and candle["low"]
        <= candle["close"]
        <= candle["high"]
        and candle["volume"] >= 0
    ):

        raise RuntimeError("Invalid OHLCV")

    return candle


# =========================
# MULTI TIMEFRAME DATA
# =========================

def get_multi_candles(symbol, granularity):

    intervals = {
        "1m": 60000,
        "5m": 300000,
        "15m": 900000
    }

    interval = intervals[granularity]

    params = {
        "symbol": symbol,
        "productType": "USDT-FUTURES",
        "granularity": granularity,
        "limit": "200"
    }

    raw = request_candles(params)

    now_ms = current_ms()

    candles = []

    for row in raw:

        candle = parse_candle(row)

        if candle["time"] > now_ms + 60000:

            raise RuntimeError(
                "Future candle timestamp"
            )

        if candle["time"] + interval <= now_ms:

            candles.append(candle)

    candles.sort(key=lambda c: c["time"])

    if not candles:

        raise RuntimeError("No closed candles")

    times = [
        c["time"] for c in candles
    ]

    if len(times) != len(set(times)):

        raise RuntimeError("Duplicate candles")

    if any(
        b - a != interval
        for a, b in zip(times, times[1:])
    ):

        raise RuntimeError("Missing candles")

    if now_ms - (
        times[-1] + interval
    ) >= interval:

        raise RuntimeError("Stale market data")

    return candles


def get_candles(symbol):

    candles = get_multi_candles(
        symbol,
        "15m"
    )

    if len(candles) < 150:

        raise RuntimeError(
            "Not enough closed candles"
        )

    return candles


# =========================
# TELEGRAM
# =========================

def send_telegram(symbol, message):

    token = os.environ.get(
        "TELEGRAM_BOT_TOKEN"
    )

    chat_id = os.environ.get(
        "TELEGRAM_CHAT_ID"
    )

    if not token or not chat_id:

        raise RuntimeError(
            "Telegram secrets missing"
        )

    keyboard = {
        "inline_keyboard": [
            [
                {
                    "text": "🔄 重新检测行情",
                    "callback_data": f"recheck:{symbol}"
                }
            ]
        ]
    }

    payload = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": message,
        "reply_markup": json.dumps(keyboard)
    }).encode("utf-8")

    url = (
        f"https://api.telegram.org/bot"
        f"{token}/sendMessage"
    )

    request = urllib.request.Request(
        url,
        data=payload,
        method="POST"
    )

    try:

        with urllib.request.urlopen(
            request,
            timeout=20
        ) as response:

            result = json.load(response)

    except Exception:

        raise RuntimeError(
            "Telegram notification failed"
        ) from None

    if not result.get("ok"):

        raise RuntimeError(
            "Telegram notification failed"
        )

    print("TELEGRAM MESSAGE SENT")


# =========================
# STRATEGY A
# EMA COMPRESSION
# =========================

def detect_compression(
    candles,
    e20,
    e60,
    e120
):

    spreads = []

    for i, candle in enumerate(candles):

        values = [
            e20[i],
            e60[i],
            e120[i]
        ]

        if any(v is None for v in values):

            spreads.append(None)

            continue

        spread = (
            max(values) - min(values)
        ) / candle["close"]

        spreads.append(spread)

    start = max(
        0,
        len(candles) - 1 - COMPRESSION_LOOKBACK
    )

    end = len(candles) - 1

    runs = []
    current_run = []

    for i in range(start, end):

        if (
            spreads[i] is not None
            and spreads[i] <= COMPRESSION_THRESHOLD
        ):

            current_run.append(i)

        else:

            if len(current_run) >= COMPRESSION_BARS:

                runs.append(current_run)

            current_run = []

    if len(current_run) >= COMPRESSION_BARS:

        runs.append(current_run)

    if not runs:

        return None, spreads[-1]

    run = runs[-1]

    zone_high = max(
        candles[i]["high"]
        for i in run
    )

    zone_low = min(
        candles[i]["low"]
        for i in run
    )

    return {
        "high": zone_high,
        "low": zone_low,
        "bars": len(run),
        "end_index": run[-1],
        "spread": spreads[run[-1]]
    }, spreads[-1]


# =========================
# ABC STRATEGIES
# =========================

def analyze_abc(symbol, candles):

    closes = [
        c["close"] for c in candles
    ]

    volumes = [
        c["volume"] for c in candles
    ]

    e20 = ema(closes, 20)
    e60 = ema(closes, 60)
    e120 = ema(closes, 120)

    last = candles[-1]
    previous = candles[-2]

    price = last["close"]

    volume_average = (
        sum(volumes[-21:-1]) / 20
    )

    volume_ratio = (
        last["volume"] / volume_average
        if volume_average > 0
        else 0
    )

    uptrend = (
        e20[-1] > e60[-1] > e120[-1]
    )

    downtrend = (
        e20[-1] < e60[-1] < e120[-1]
    )

    direction = None
    strategy = None
    reason = None

    compression, spread = detect_compression(
        candles,
        e20,
        e60,
        e120
    )

    print(f"\nSYMBOL: {symbol}")
    print("VERSION:", VERSION)
    print("Close:", price)
    print("EMA20:", e20[-1])
    print("EMA60:", e60[-1])
    print("EMA120:", e120[-1])
    print("Volume ratio:", round(volume_ratio, 3))

    if spread is not None:

        print(
            "EMA spread:",
            round(spread * 100, 4),
            "%"
        )

    print("Compression zone:", compression)

    # ABC retains its original volume filter.

    if volume_ratio < VOLUME_RATIO:

        print("DECISION: LOW VOLUME")

        return None

    # =========================
    # A: COMPRESSION BREAKOUT
    # =========================

    if compression is not None:

        zone_high = compression["high"]
        zone_low = compression["low"]

        highest_ema = max(
            e20[-1],
            e60[-1],
            e120[-1]
        )

        lowest_ema = min(
            e20[-1],
            e60[-1],
            e120[-1]
        )

        prior_highest_ema = max(
            e20[-2],
            e60[-2],
            e120[-2]
        )

        prior_lowest_ema = min(
            e20[-2],
            e60[-2],
            e120[-2]
        )

        long_boundary = max(
            zone_high,
            highest_ema
        )

        short_boundary = min(
            zone_low,
            lowest_ema
        )

        prior_long_boundary = max(
            zone_high,
            prior_highest_ema
        )

        prior_short_boundary = min(
            zone_low,
            prior_lowest_ema
        )

        no_previous_long_break = all(
            c["close"] <= zone_high
            for c in candles[
                compression["end_index"] + 1:-1
            ]
        )

        no_previous_short_break = all(
            c["close"] >= zone_low
            for c in candles[
                compression["end_index"] + 1:-1
            ]
        )

        expanding = (
            spread is not None
            and spread > compression["spread"]
        )

        if (
            price > long_boundary
            and previous["close"] <= prior_long_boundary
            and no_previous_long_break
            and e20[-1] > e20[-2]
            and expanding
            and last["close"] > last["open"]
        ):

            direction = "LONG"
            strategy = "A"
            reason = "EMA均线密集放量向上突破"

        elif (
            price < short_boundary
            and previous["close"] >= prior_short_boundary
            and no_previous_short_break
            and e20[-1] < e20[-2]
            and expanding
            and last["close"] < last["open"]
        ):

            direction = "SHORT"
            strategy = "A"
            reason = "EMA均线密集放量向下突破"

    # =========================
    # B: FIRST EMA20 RETEST
    # =========================

    def long_retest(i):

        return (
            e20[i] is not None
            and e60[i] is not None
            and e120[i] is not None
            and e20[i] > e60[i] > e120[i]
            and candles[i]["low"] <= e20[i]
            and candles[i]["close"] >= e20[i]
        )

    def short_retest(i):

        return (
            e20[i] is not None
            and e60[i] is not None
            and e120[i] is not None
            and e20[i] < e60[i] < e120[i]
            and candles[i]["high"] >= e20[i]
            and candles[i]["close"] <= e20[i]
        )

    recent_long = [
        i for i in range(
            len(candles) - 10,
            len(candles)
        )
        if long_retest(i)
    ]

    recent_short = [
        i for i in range(
            len(candles) - 10,
            len(candles)
        )
        if short_retest(i)
    ]

    first_long = (
        len(recent_long) == 1
        and recent_long[0] == len(candles) - 1
    )

    first_short = (
        len(recent_short) == 1
        and recent_short[0] == len(candles) - 1
    )

    if direction is None:

        if (
            uptrend
            and first_long
            and price > previous["close"]
        ):

            direction = "LONG"
            strategy = "B"
            reason = "第一次回踩EMA20"

        elif (
            downtrend
            and first_short
            and price < previous["close"]
        ):

            direction = "SHORT"
            strategy = "B"
            reason = "第一次反抽EMA20"

    # =========================
    # C: BOS BREAKOUT
    # =========================

    prior_high = max(
        c["high"]
        for c in candles[-21:-1]
    )

    prior_low = min(
        c["low"]
        for c in candles[-21:-1]
    )

    if direction is None:

        if (
            uptrend
            and price > prior_high
            and previous["close"] <= prior_high
        ):

            direction = "LONG"
            strategy = "C"
            reason = "20根K线向上突破"

        elif (
            downtrend
            and price < prior_low
            and previous["close"] >= prior_low
        ):

            direction = "SHORT"
            strategy = "C"
            reason = "20根K线向下突破"

    if direction is None:

        print("DECISION: NO SIGNAL")

        return None

    # =========================
    # ABC RISK PLAN
    # =========================

    if direction == "LONG":

        stop = min(
            c["low"]
            for c in candles[-5:]
        )

        if not 0 < stop < price:

            return None

    else:

        stop = max(
            c["high"]
            for c in candles[-5:]
        )

        if stop <= price:

            return None

    try:

        plan = build_risk_plan(
            entry=price,
            stop=stop,
            direction=direction,
            risk_budget=MAX_RISK,
            max_notional=CAPITAL * MAX_LEVERAGE,
            required_rr=MIN_RR
        )

    except ValueError as error:

        print(
            "RISK PLAN REJECTED:",
            str(error)
        )

        return None

    if (
        plan["notional"] < 5
        or plan["net_rr"] < MIN_RR - 1e-9
    ):

        print("DECISION: REJECTED")

        return None

    signal = {
        "version": VERSION,
        "symbol": symbol,
        "strategy": strategy,
        "reason": reason,
        "direction": direction,
        "entry": price,
        "stop": stop,
        "target": plan["target"],
        "quantity": plan["quantity"],
        "notional": plan["notional"],
        "estimated_loss": plan["estimated_loss"],
        "estimated_cost": plan["estimated_cost"],
        "net_profit": plan["net_profit"],
        "net_rr": plan["net_rr"],
        "volume_ratio": volume_ratio,
        "ema_spread": spread,
        "compression": compression,
        "candle_time": last["time"] + CANDLE_MS,
        "timeframe": "15m",
        "max_age_ms": CANDLE_MS,
        "signal_id": (
            f"{symbol}-{last['time']}-{direction}"
        )
    }

    print("DECISION: CANDIDATE SIGNAL")
    print("STRATEGY:", strategy)
    print("SIGNAL ID:", signal["signal_id"])

    return signal


# =========================
# ORB STATUS
# =========================

def set_orb_status(symbol, status):

    ORB_STATUS[symbol] = status

    print("ORB:", status)


def get_orb_status(symbol):

    return ORB_STATUS.get(
        symbol,
        "尚未完成检测"
    )


def orb_session_status():

    now = datetime.now(NY_TZ)

    minutes = now.hour * 60 + now.minute

    if now.weekday() >= 5:

        return "周末暂停检测"

    if minutes < 570:

        return "等待纽约开盘"

    if minutes < 575:

        return "正在建立开盘区间"

    if minutes >= 660:

        return "今日ORB交易窗口已结束"

    return "交易窗口开放，等待检测"


# =========================
# ORB SESSION
# =========================

def orb_session():

    now_ny = datetime.now(NY_TZ)

    session_open = now_ny.replace(
        hour=9,
        minute=30,
        second=0,
        microsecond=0
    )

    range_end = (
        session_open + timedelta(minutes=5)
    )

    session_end = (
        session_open + timedelta(minutes=90)
    )

    if now_ny.weekday() >= 5:

        return None

    if not range_end <= now_ny < session_end:

        return None

    return {
        "open": session_open,
        "range_end": range_end,
        "end": session_end
    }


# =========================
# PREVIOUS SESSION LEVELS
# =========================

def get_previous_ny_levels(symbol, session):

    previous_day = (
        session["open"] - timedelta(days=1)
    )

    while previous_day.weekday() >= 5:

        previous_day -= timedelta(days=1)

    previous_open = previous_day.replace(
        hour=9,
        minute=30,
        second=0,
        microsecond=0
    )

    previous_close = previous_day.replace(
        hour=16,
        minute=0,
        second=0,
        microsecond=0
    )

    start_ms = int(
        previous_open.timestamp() * 1000
    )

    end_ms = int(
        previous_close.timestamp() * 1000
    )

    params = {
        "symbol": symbol,
        "productType": "USDT-FUTURES",
        "granularity": "15m",
        "startTime": str(start_ms),
        "endTime": str(end_ms),
        "limit": "100"
    }

    raw = request_candles(params)

    candles = [
        parse_candle(row)
        for row in raw
    ]

    levels = previous_session_levels(
        candles=candles,
        session_start_ms=start_ms,
        session_end_ms=end_ms,
        interval_ms=900000
    )

    print(
        "PREVIOUS NY SESSION:",
        previous_open.date()
    )

    print("PDH:", levels["pdh"])
    print("PDL:", levels["pdl"])

    return levels


# =========================
# ORB SIGNAL AGE
# =========================

def orb_signal_is_fresh(candle_time):

    age = current_ms() - candle_time

    return (
        0 <= age < ORB_SIGNAL_MAX_AGE_MS
    )


# =========================
# CONFIRMATION VOLUME
# =========================

def confirmation_volume_ratio(
    candles,
    candle_time
):

    confirmation_open = (
        candle_time - 60000
    )

    for i, candle in enumerate(candles):

        if candle["time"] != confirmation_open:

            continue

        previous_volumes = [
            c["volume"]
            for c in candles[
                max(0, i - 20):i
            ]
        ]

        if len(previous_volumes) < 20:

            return 0.0

        average_volume = (
            sum(previous_volumes)
            / len(previous_volumes)
        )

        if average_volume <= 0:

            return 0.0

        return (
            candle["volume"]
            / average_volume
        )

    return 0.0


# =========================
# ORB SIGNAL REVALIDATION
# =========================

def revalidate_orb_setup(
    setup,
    candles,
    orb_high,
    orb_low
):

    direction = setup["direction"]

    candle_time = setup["candle_time"]

    stop = setup["stop"]

    subsequent = [
        c for c in candles
        if c["time"] >= candle_time
    ]

    for candle in subsequent:

        if direction == "LONG":

            if (
                candle["close"] <= orb_high
                or candle["low"] <= stop
            ):

                return False

        elif direction == "SHORT":

            if (
                candle["close"] >= orb_low
                or candle["high"] >= stop
            ):

                return False

        else:

            return False

    return True


# =========================
# STRATEGY D
# ORB V3.3
# =========================

def analyze_orb(symbol):

    session = orb_session()

    if session is None:

        return None

    print(f"\nORB V{VERSION} SCAN: {symbol}")

    print(
        "NEW YORK:",
        datetime.now(NY_TZ).isoformat()
    )

    print(
        "GERMANY:",
        datetime.now(DE_TZ).isoformat()
    )

    opening_ms = int(
        session["open"].timestamp() * 1000
    )

    range_end_ms = int(
        session["range_end"].timestamp() * 1000
    )

    session_end_ms = int(
        session["end"].timestamp() * 1000
    )

    candles_1m = get_multi_candles(
        symbol,
        "1m"
    )

    orb = opening_range(
        candles_1m,
        opening_ms
    )

    orb_high = orb["high"]
    orb_low = orb["low"]

    print("ORB HIGH:", orb_high)
    print("ORB LOW:", orb_low)

    session_candles = [
        c for c in candles_1m
        if range_end_ms <= c["time"]
        and c["time"] + 60000 <= session_end_ms
    ]

    if len(session_candles) < 2:

        set_orb_status(
            symbol,
            "WAITING FOR SESSION DATA"
        )

        return None

    if session_candles[0]["time"] != range_end_ms:

        set_orb_status(
            symbol,
            "INCOMPLETE SESSION DATA"
        )

        return None

    setup = detect_setup(
        session_candles,
        orb_high,
        orb_low
    )

    set_orb_status(
        symbol,
        setup["status"]
    )

    print(
        "FALSE BREAKOUTS:",
        setup.get("false_breakouts", 0)
    )

    if setup["status"] != "CONFIRMED":

        return None

    candle_time = setup["candle_time"]

    if orb_session() is None:

        set_orb_status(
            symbol,
            "SESSION CLOSED"
        )

        return None

    if not orb_signal_is_fresh(candle_time):

        set_orb_status(
            symbol,
            "SIGNAL EXPIRED"
        )

        return None

    if not revalidate_orb_setup(
        setup,
        candles_1m,
        orb_high,
        orb_low
    ):

        set_orb_status(
            symbol,
            "SIGNAL INVALIDATED"
        )

        return None

    # =========================
    # RISK PLAN
    # =========================

    plan = build_orb_plan(
        setup=setup,
        risk_budget=MAX_RISK,
        max_notional=CAPITAL * MAX_LEVERAGE
    )

    if plan is None:

        set_orb_status(
            symbol,
            "RISK PLAN REJECTED"
        )

        return None

    if plan["notional"] < 5:

        set_orb_status(
            symbol,
            "NOTIONAL TOO SMALL"
        )

        return None

    if plan["net_rr"] < ORB_MIN_RR - 1e-9:

        set_orb_status(
            symbol,
            "INVALID THEORETICAL RR"
        )

        return None

    # =========================
    # VOLUME: ADVISORY ONLY
    # =========================

    volume_ratio = confirmation_volume_ratio(
        candles_1m,
        candle_time
    )

    print(
        "ORB CONFIRMATION VOLUME RATIO:",
        round(volume_ratio, 3)
    )

    print(
        "ORB VOLUME FILTER: ADVISORY ONLY"
    )

    if volume_ratio < VOLUME_RATIO:

        print(
            "ORB WARNING: LOW VOLUME"
        )

    # =========================
    # PDH / PDL: OPTIONAL
    # =========================

    pdh = None
    pdl = None

    try:

        levels = get_previous_ny_levels(
            symbol,
            session
        )

        pdh = levels["pdh"]
        pdl = levels["pdl"]

    except Exception as error:

        print(
            "ORB WARNING: PDH/PDL UNAVAILABLE:",
            type(error).__name__,
            str(error)
        )

    # =========================
    # RECHECK SIGNAL AFTER API
    # =========================

    if orb_session() is None:

        set_orb_status(
            symbol,
            "SESSION CLOSED"
        )

        return None

    if not orb_signal_is_fresh(candle_time):

        set_orb_status(
            symbol,
            "SIGNAL EXPIRED AFTER DATA REQUEST"
        )

        return None

    # Refresh closed candles if another
    # minute has completed during analysis.

    latest_close_time = (
        candles_1m[-1]["time"] + 60000
    )

    if current_ms() >= latest_close_time + 60000:

        refreshed = get_multi_candles(
            symbol,
            "1m"
        )

        if not revalidate_orb_setup(
            setup,
            refreshed,
            orb_high,
            orb_low
        ):

            set_orb_status(
                symbol,
                "SIGNAL INVALIDATED AFTER REFRESH"
            )

            return None

    if (
        orb_session() is None
        or not orb_signal_is_fresh(candle_time)
    ):

        set_orb_status(
            symbol,
            "SIGNAL NO LONGER VALID"
        )

        return None

    direction = setup["direction"]

    reason = (
        "ORB向上突破回踩及价格行为确认"
        if direction == "LONG"
        else "ORB向下突破反抽及价格行为确认"
    )

    # =========================
    # SIGNAL
    # =========================

    signal = {
        "version": VERSION,
        "symbol": symbol,
        "strategy": "D",
        "reason": reason,
        "direction": direction,
        "entry": plan["entry"],
        "stop": plan["stop"],
        "target": plan["target"],
        "quantity": plan["quantity"],
        "notional": plan["notional"],
        "estimated_loss": plan["estimated_loss"],
        "estimated_cost": plan["estimated_cost"],
        "net_profit": plan["net_profit"],
        "net_rr": plan["net_rr"],
        "volume_ratio": volume_ratio,
        "volume_filter_mode": "ADVISORY",
        "ema_spread": None,
        "compression": None,
        "candle_time": candle_time,
        "timeframe": "1m",
        "max_age_ms": ORB_SIGNAL_MAX_AGE_MS,
        "orb_high": orb_high,
        "orb_low": orb_low,
        "pdh": pdh,
        "pdl": pdl,
        "breakout_time": setup["breakout_time"],
        "false_breakouts": setup["false_breakouts"],
        "signal_id": (
            f"{symbol}-ORB-"
            f"{session['open'].date()}-"
            f"{direction}"
        )
    }

    print("ORB: CANDIDATE SIGNAL")
    print("STRATEGY: D")
    print("DIRECTION:", direction)
    print("ENTRY:", signal["entry"])
    print("STOP:", signal["stop"])
    print("REFERENCE TARGET:", signal["target"])
    print("REFERENCE NET RR:", signal["net_rr"])

    print(
        "SIGNAL AGE MS:",
        current_ms() - candle_time
    )

    return signal


# =========================
# COMBINED SIGNAL ENGINE
# =========================

ABC_ANALYZE_SIGNAL = analyze_abc


def analyze_signal(symbol, candles):

    set_orb_status(
        symbol,
        orb_session_status()
    )

    # Strategy D receives priority
    # during the New York session.

    if orb_session() is not None:

        try:

            orb_signal = analyze_orb(symbol)

            if orb_signal is not None:

                market_candles = [
                    c for c in candles
                    if c["time"] + CANDLE_MS
                    <= orb_signal["candle_time"]
                ]

                filtered = apply_market_filter(
                    orb_signal,
                    market_candles
                )

                if (
                    filtered is not None
                    and orb_session() is not None
                    and orb_signal_is_fresh(
                        filtered["candle_time"]
                    )
                ):

                    set_orb_status(
                        symbol,
                        "发现策略D候选信号"
                    )

                    return filtered

                set_orb_status(
                    symbol,
                    "ORB FILTERED OR EXPIRED"
                )

        except Exception as error:

            set_orb_status(
                symbol,
                "检测失败，行情接口或数据异常"
            )

            print(
                "ORB SCAN FAILED:",
                symbol,
                type(error).__name__,
                str(error)
            )

    # If D has no valid signal,
    # continue checking A/B/C.

    signal = ABC_ANALYZE_SIGNAL(
        symbol,
        candles
    )

    if signal is None:

        return None

    market_candles = [
        c for c in candles
        if c["time"] + CANDLE_MS
        <= signal["candle_time"]
    ]

    return apply_market_filter(
        signal,
        market_candles
    )


# =========================
# MESSAGE FORMATTING
# =========================

def format_optional_price(value):

    if value is None:

        return "N/A"

    return f"{float(value):.6f}"


def format_signal(signal):

    candle_dt = datetime.fromtimestamp(
        signal["candle_time"] / 1000,
        timezone.utc
    )

    candle_time = candle_dt.strftime(
        "%Y-%m-%d %H:%M UTC"
    )

    direction_text = (
        "做多 LONG"
        if signal["direction"] == "LONG"
        else "做空 SHORT"
    )

    is_orb = signal["strategy"] == "D"

    strategy_name = (
        "ORB 1m"
        if is_orb
        else "15m"
    )

    spread = signal.get("ema_spread")

    spread_text = (
        f"{spread * 100:.4f}%"
        if spread is not None
        else "N/A"
    )

    message = (
        f"📊 Bitget {strategy_name} 策略 V{VERSION}\n\n"
        f"币种：{signal['symbol']}\n"
        f"策略：{signal['strategy']}\n"
        f"方向：{direction_text}\n"
        f"原因：{signal['reason']}\n"
        f"K线收盘：{candle_time}\n\n"
        f"参考入场价：{signal['entry']:.6f}\n"
        f"初始止损：{signal['stop']:.6f}\n"
        f"参考本金：{CAPITAL:.2f} U\n"
        f"理论数量：{signal['quantity']:.8f}\n"
        f"名义仓位：{signal['notional']:.2f} U\n"
        f"预计亏损：{signal['estimated_loss']:.2f} U\n\n"
        f"成交量倍率：{signal['volume_ratio']:.2f}\n"
    )

    if is_orb:

        ny_time = candle_dt.astimezone(
            NY_TZ
        ).strftime("%H:%M")

        de_time = candle_dt.astimezone(
            DE_TZ
        ).strftime("%H:%M")

        tp1 = signal.get(
            "orb_selected_target"
        )

        message += (
            "\n===== ORB交易信息 =====\n"
            f"纽约时间：{ny_time}\n"
            f"德国时间：{de_time}\n"
            f"ORB最高价：{signal['orb_high']:.6f}\n"
            f"ORB最低价：{signal['orb_low']:.6f}\n"
            f"PDH：{format_optional_price(signal.get('pdh'))}\n"
            f"PDL：{format_optional_price(signal.get('pdl'))}\n"
            f"假突破次数：{signal['false_breakouts']}\n"
            f"信号有效期：{ORB_SIGNAL_MAX_AGE_MS // 1000}秒\n"
            "成交量：仅参考，不强制过滤\n"
            "\n===== V3.3计划止盈规则 =====\n"
            f"{ORB_BREAKEVEN_R:g}R：启动保本保护\n"
            f"{ORB_TP1_R:g}R：止盈{ORB_TP1_RATIO * 100:g}%\n"
            f"TP1参考价：{format_optional_price(tp1)}\n"
            f"{ORB_TRAIL_START_R:g}R：启动移动止损\n"
            "剩余仓位：动态管理\n"
            "以上为计划规则，实际执行需由交易程序确认。\n"
        )

        reference_rr = signal.get(
            "market_reference_rr"
        )

        reference_text = (
            f"{reference_rr:.2f}R"
            if reference_rr is not None
            else "N/A"
        )

        message += (
            "\n===== 市场空间参考 =====\n"
            f"市场结构目标："
            f"{format_optional_price(signal.get('market_reference_target'))}\n"
            f"结构参考盈亏比：{reference_text}\n"
            "市场空间模式：ADVISORY\n"
        )

        warnings = signal.get(
            "market_warnings",
            []
        )

        if warnings:

            message += "\n市场风险提示：\n"

            for warning in warnings:

                message += f"- {warning}\n"

    else:

        message += (
            f"均线距离：{spread_text}\n"
            f"参考止盈：{signal['target']:.6f}\n"
            f"预计净利润：{signal['net_profit']:.2f} U\n"
            f"预计净盈亏比：1:{signal['net_rr']:.2f}\n"
        )

        if "market_rr" in signal:

            message += (
                "\n===== 市场盈利空间 =====\n"
                f"关键支撑/阻力："
                f"{signal['market_obstacle']:.6f}\n"
                f"市场参考目标："
                f"{signal['market_target']:.6f}\n"
                f"市场净盈亏比："
                f"1:{signal['market_rr']:.2f}\n"
                f"ATR：{signal['market_atr']:.6f}\n"
                "市场空间检查：通过\n"
            )

    message += (
        "\n===== 风险限制 =====\n"
        f"每日计划亏损上限：{MAX_DAILY_LOSS:.2f} U\n"
        f"最多同时持仓：{MAX_POSITIONS}笔\n"
        "以上限制需在交易前检查。\n\n"
        "⚠️ 候选信号，并非实际成交报价。\n"
        "手续费、滑点及强平可能扩大亏损。\n"
        "入场前必须重新检查价格与风险。"
    )

    return message


# =========================
# COMPATIBILITY
# =========================

def analyze(symbol, candles):

    signal = analyze_signal(
        symbol,
        candles
    )

    if signal is None:

        return None

    return format_signal(signal)


# =========================
# MAIN
# =========================

def main():

    mode = os.environ.get(
        "MONITOR_MODE",
        "monitor"
    ).strip().lower()

    selected_symbol = os.environ.get(
        "RECHECK_SYMBOL",
        ""
    ).strip().upper()

    if mode not in (
        "monitor",
        "recheck"
    ):

        raise RuntimeError(
            "Invalid monitor mode"
        )

    if mode == "recheck":

        if selected_symbol not in SYMBOLS:

            raise RuntimeError(
                "Invalid recheck symbol"
            )

        symbols = [selected_symbol]

    else:

        symbols = SYMBOLS

    print("STRATEGY VERSION:", VERSION)
    print("MODE:", mode)
    print("SYMBOLS:", symbols)

    failures = []

    for symbol in symbols:

        try:

            candles = get_candles(symbol)

            print(
                f"DATA SUCCESS: {symbol}, "
                f"{len(candles)} closed candles"
            )

            signal = analyze_signal(
                symbol,
                candles
            )

            if signal:

                message = format_signal(
                    signal
                )

                if mode == "recheck":

                    message = (
                        "🔄 重新检测结果\n\n"
                        + message
                    )

                send_telegram(
                    symbol,
                    message
                )

            elif mode == "recheck":

                last = candles[-1]

                checked_time = datetime.now(
                    timezone.utc
                ).strftime(
                    "%Y-%m-%d %H:%M UTC"
                )

                candle_time = datetime.fromtimestamp(
                    (
                        last["time"] + CANDLE_MS
                    ) / 1000,
                    timezone.utc
                ).strftime(
                    "%Y-%m-%d %H:%M UTC"
                )

                message = (
                    "🔄 重新检测结果\n\n"
                    f"策略版本：V{VERSION}\n"
                    f"币种：{symbol}\n"
                    f"检测时间：{checked_time}\n"
                    f"K线收盘：{candle_time}\n"
                    f"最近收盘价：{last['close']:.6f}\n\n"
                    "❌ 当前没有符合策略的候选信号。\n"
                    "继续等待。\n\n"
                    "已检测：\n"
                    "A. 均线密集突破\n"
                    "B. 首次EMA20回踩\n"
                    "C. BOS结构突破\n"
                    "D. 纽约开盘区间突破（ORB）\n\n"
                    f"策略D状态：{get_orb_status(symbol)}"
                )

                send_telegram(
                    symbol,
                    message
                )

        except Exception as error:

            print(
                f"PROCESS FAILED: {symbol}: "
                f"{type(error).__name__}: {error}"
            )

            failures.append(symbol)

            if mode == "recheck":

                try:

                    send_telegram(
                        symbol,
                        f"⚠️ {symbol} 重新检测失败。\n"
                        "暂时无法确认行情，请稍后重试。"
                    )

                except Exception:

                    print(
                        "Failure notification unavailable"
                    )

    if failures:

        raise RuntimeError(
            "Processing failed: "
            + ", ".join(failures)
        )


if __name__ == "__main__":

    main()
