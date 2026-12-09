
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
    detect_momentum_setup,
    build_orb_plan
)


from market_space import apply_market_filter


# =========================
# VERSION
# =========================

VERSION = "3.5"

SYMBOLS = [
    "BTCUSDT",
    "ETHUSDT",
    "SOLUSDT"
]

BASE_URL = (
    "https://api.bitget.com"
    "/api/v2/mix/market/candles"
)

CAPITAL = 145.0
MAX_RISK = 5.0
MAX_DAILY_LOSS = 10.0
MAX_POSITIONS = 3
MAX_LEVERAGE = 100


# =========================
# ABC RESEARCH SETTINGS
# =========================


ABC_RESEARCH_ONLY = False
C_STRATEGY_ENABLED = False


VOLUME_RATIO = 1.2

COMPRESSION_THRESHOLD = 0.003
COMPRESSION_BARS = 2
COMPRESSION_LOOKBACK = 60

MA_PERIODS = (20, 60, 120)

A_CONFIRM_BARS = 2

RETEST_TOLERANCE_ATR = 0.15
STOP_BUFFER_ATR = 0.15

ABC_RESEARCH_RISK = 0.5

A_MIN_RR = 3.0
B_MIN_RR = 3.0
C_MIN_RR = 2.0

C_BREAKOUT_LOOKBACK = 20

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
        datetime.now(
            timezone.utc
        ).timestamp() * 1000
    )


# =========================
# MOVING AVERAGES
# =========================

def sma(values, period):

    if period <= 0:
        raise ValueError("Invalid SMA period")

    if len(values) < period:
        raise RuntimeError("Not enough SMA data")

    result = [None] * len(values)

    running_sum = sum(values[:period])

    result[period - 1] = (
        running_sum / period
    )

    for i in range(period, len(values)):

        running_sum += (
            values[i] - values[i - period]
        )

        result[i] = running_sum / period

    return result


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


def calculate_dual_ma(candles):

    closes = [
        c["close"]
        for c in candles
    ]

    return {
        "ma20": sma(closes, 20),
        "ma60": sma(closes, 60),
        "ma120": sma(closes, 120),
        "ema20": ema(closes, 20),
        "ema60": ema(closes, 60),
        "ema120": ema(closes, 120)
    }


def ma_values(indicators, index):

    values = [
        indicators[key][index]
        for key in indicators
    ]

    if any(v is None for v in values):

        return None

    return values


def ma_boundaries(indicators, index):

    values = ma_values(
        indicators,
        index
    )

    if values is None:

        return None

    return {
        "high": max(values),
        "low": min(values)
    }


def ma_spread(candles, indicators, index):

    bounds = ma_boundaries(
        indicators,
        index
    )

    if bounds is None:

        return None

    return (
        bounds["high"] - bounds["low"]
    ) / candles[index]["close"]


# =========================
# ATR
# =========================

def atr_series(candles, period=14):

    result = [None] * len(candles)

    true_ranges = []

    for i, candle in enumerate(candles):

        if i == 0:

            tr = (
                candle["high"]
                - candle["low"]
            )

        else:

            previous_close = (
                candles[i - 1]["close"]
            )

            tr = max(
                candle["high"] - candle["low"],
                abs(
                    candle["high"]
                    - previous_close
                ),
                abs(
                    candle["low"]
                    - previous_close
                )
            )

        true_ranges.append(tr)

        if i >= period - 1:

            result[i] = (
                sum(
                    true_ranges[
                        i - period + 1:i + 1
                    ]
                ) / period
            )

    return result


# =========================
# TREND
# =========================

def dual_trend(indicators, index):

    values = ma_values(
        indicators,
        index
    )

    if values is None:

        return None

    bullish = (
        indicators["ma20"][index]
        > indicators["ma60"][index]
        > indicators["ma120"][index]

        and

        indicators["ema20"][index]
        > indicators["ema60"][index]
        > indicators["ema120"][index]
    )

    bearish = (
        indicators["ma20"][index]
        < indicators["ma60"][index]
        < indicators["ma120"][index]

        and

        indicators["ema20"][index]
        < indicators["ema60"][index]
        < indicators["ema120"][index]
    )

    if bullish:

        return "LONG"

    if bearish:

        return "SHORT"

    return None


# =========================
# MARKET DATA REQUEST
# =========================

def request_candles(params):

    url = BASE_URL + "?" + (
        urllib.parse.urlencode(params)
    )

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent":
                "BitgetSignalMonitor/3.5"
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
            + str(
                result.get(
                    "msg",
                    "Unknown"
                )
            )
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

        raise RuntimeError(
            "Invalid market data"
        )

    if not (
        0 < candle["low"]
        <= candle["open"]
        <= candle["high"]

        and

        candle["low"]
        <= candle["close"]
        <= candle["high"]

        and

        candle["volume"] >= 0
    ):

        raise RuntimeError(
            "Invalid OHLCV"
        )

    return candle


# =========================
# MULTI TIMEFRAME
# =========================

def get_multi_candles(
    symbol,
    granularity
):

    intervals = {
        "1m": 60000,
        "5m": 300000,
        "15m": 900000,
        "1H": 3600000,
        "4H": 14400000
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

    candles.sort(
        key=lambda c: c["time"]
    )

    if not candles:

        raise RuntimeError(
            "No closed candles"
        )

    times = [
        c["time"]
        for c in candles
    ]

    if len(times) != len(set(times)):

        raise RuntimeError(
            "Duplicate candles"
        )

    if any(
        b - a != interval
        for a, b in zip(
            times,
            times[1:]
        )
    ):

        raise RuntimeError(
            "Missing candles"
        )

    if now_ms - (
        times[-1] + interval
    ) >= interval:

        raise RuntimeError(
            "Stale market data"
        )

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
                    "text":
                        "🔄 重新检测行情",
                    "callback_data":
                        f"recheck:{symbol}"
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
# SIX MA COMPRESSION
# =========================

def find_compression_zones(
    candles,
    indicators
):

    zones = []

    run = []

    def finish_run(indices):

        if len(indices) < COMPRESSION_BARS:

            return

        all_values = []

        for i in indices:

            values = ma_values(
                indicators,
                i
            )

            if values is not None:

                all_values.extend(values)

        if not all_values:

            return

        zones.append({
            "start_index": indices[0],
            "end_index": indices[-1],
            "start_time":
                candles[indices[0]]["time"],
            "end_time":
                candles[indices[-1]]["time"],
            "high": max(all_values),
            "low": min(all_values),
            "bars": len(indices),
            "spread": ma_spread(
                candles,
                indicators,
                indices[-1]
            )
        })

    for i in range(len(candles)):

        spread = ma_spread(
            candles,
            indicators,
            i
        )

        if (
            spread is not None
            and spread <= COMPRESSION_THRESHOLD
        ):

            run.append(i)

        else:

            finish_run(run)

            run = []

    finish_run(run)

    return zones


# =========================
# COMPRESSION COMPATIBILITY
# =========================

def detect_compression(
    candles,
    e20=None,
    e60=None,
    e120=None
):

    indicators = calculate_dual_ma(
        candles
    )

    zones = find_compression_zones(
        candles[:-1],
        {
            key: values[:-1]
            for key, values
            in indicators.items()
        }
    )

    spread = ma_spread(
        candles,
        indicators,
        len(candles) - 1
    )

    if not zones:

        return None, spread

    zone = zones[-1]

    if (
        len(candles) - 1
        - zone["end_index"]
        > COMPRESSION_LOOKBACK
    ):

        return None, spread

    return zone, spread


# =========================
# STRATEGY A / B STATE
# =========================

def find_dual_ma_setups(
    candles,
    indicators,
    atr_values
):

    last_index = len(candles) - 1

    closed_indicators = {
        key: values[:-1]
        for key, values
        in indicators.items()
    }

    zones = find_compression_zones(
        candles[:-1],
        closed_indicators
    )

    if not zones:

        return None, None, None

    zone = zones[-1]

    start = zone["end_index"] + 1

    if (
        last_index - zone["end_index"]
        > COMPRESSION_LOOKBACK
    ):

        return None, None, zone

    direction = None

    first_breakout = None

    confirmed_index = None

    confirmation_count = 0

    first_retest_consumed = False

    price_detached = False

    a_setup = None

    b_setup = None

    for i in range(
        start,
        len(candles)
    ):

        candle = candles[i]

        bounds = ma_boundaries(
            indicators,
            i
        )

        atr = atr_values[i]

        if (
            bounds is None
            or atr is None
            or atr <= 0
        ):

            continue

        close = candle["close"]

        upper = max(
            zone["high"],
            bounds["high"]
        )

        lower = min(
            zone["low"],
            bounds["low"]
        )

        side = None

        if close > upper:

            side = "LONG"

        elif close < lower:

            side = "SHORT"

        # =====================
        # FIND BREAKOUT
        # =====================

        if direction is None:

            if side is None:

                continue

            direction = side

            first_breakout = i

            confirmation_count = 1

            confirmed_index = None

            first_retest_consumed = False

            price_detached = False

            continue

        # =====================
        # INVALIDATE OR RESET
        # =====================

        if (
            direction == "LONG"
            and close < zone["low"]
        ) or (
            direction == "SHORT"
            and close > zone["high"]
        ):

            direction = side

            first_breakout = (
                i if side else None
            )

            confirmation_count = (
                1 if side else 0
            )

            confirmed_index = None

            first_retest_consumed = False

            price_detached = False

            continue

        # =====================
        # A: BREAKOUT CONFIRM
        # =====================

        if confirmed_index is None:

            if side == direction:

                confirmation_count += 1

            else:

                direction = None

                first_breakout = None

                confirmation_count = 0

                continue

            if (
                confirmation_count
                >= A_CONFIRM_BARS
            ):

                confirmed_index = i

                if i == last_index:

                    if direction == "LONG":

                        stop = (
                            min(
                                zone["low"],
                                bounds["low"]
                            )
                            - STOP_BUFFER_ATR * atr
                        )

                    else:

                        stop = (
                            max(
                                zone["high"],
                                bounds["high"]
                            )
                            + STOP_BUFFER_ATR * atr
                        )

                    a_setup = {
                        "strategy": "A",
                        "direction": direction,
                        "reason":
                            "六均线密集突破站稳",
                        "entry": close,
                        "stop": stop,
                        "compression": zone,
                        "breakout_index":
                            first_breakout,
                        "confirmation_index": i
                    }

                # B cannot occur on
                # A confirmation candle.

                continue

        # =====================
        # B: FIRST MA20 RETEST
        # =====================

        ma20 = indicators["ma20"][i]

        ema20 = indicators["ema20"][i]

        fast_high = max(ma20, ema20)

        fast_low = min(ma20, ema20)

        tolerance = (
            RETEST_TOLERANCE_ATR * atr
        )

        trend = dual_trend(
            indicators,
            i
        )

        if first_retest_consumed:

            continue

        if direction == "LONG":

            detached = (
                candle["low"]
                > fast_high + tolerance
            )

            touched = (
                candle["low"]
                <= fast_high + tolerance
            )

            invalid = (
                close < fast_low - tolerance
            )

            recovered = (
                close > fast_high
                and close > candle["open"]
            )

            stop = (
                min(
                    candle["low"],
                    fast_low
                )
                - STOP_BUFFER_ATR * atr
            )

        else:

            detached = (
                candle["high"]
                < fast_low - tolerance
            )

            touched = (
                candle["high"]
                >= fast_low - tolerance
            )

            invalid = (
                close > fast_high + tolerance
            )

            recovered = (
                close < fast_low
                and close < candle["open"]
            )

            stop = (
                max(
                    candle["high"],
                    fast_high
                )
                + STOP_BUFFER_ATR * atr
            )

        if invalid:

            first_retest_consumed = True

            continue

        if not price_detached:

            if detached:

                price_detached = True

            continue

        if touched:

            first_retest_consumed = True

            if (
                recovered
                and trend == direction
                and i == last_index
            ):

                b_setup = {
                    "strategy": "B",
                    "direction": direction,
                    "reason":
                        "密集突破后首次回踩20均线",
                    "entry": close,
                    "stop": stop,
                    "compression": zone,
                    "breakout_index":
                        first_breakout,
                    "confirmation_index": i
                }

    return a_setup, b_setup, zone


# =========================
# STRATEGY C
# INDEPENDENT BOS CONTROL
# =========================

def find_bos_setup(
    candles,
    indicators,
    volume_ratio
):

    if len(candles) < 121:

        return None

    if volume_ratio < VOLUME_RATIO:

        print("C: LOW VOLUME")

        return None

    price = candles[-1]["close"]

    e20 = indicators["ema20"][-1]
    e60 = indicators["ema60"][-1]
    e120 = indicators["ema120"][-1]

    if any(
        value is None
        for value in (e20, e60, e120)
    ):

        return None

    previous = candles[
        -C_BREAKOUT_LOOKBACK - 1:-1
    ]

    prior_high = max(
        c["high"]
        for c in previous
    )

    prior_low = min(
        c["low"]
        for c in previous
    )

    if (
        e20 > e60 > e120
        and price > prior_high
    ):

        return {
            "strategy": "C",
            "direction": "LONG",
            "reason":
                "20根K线向上结构突破",
            "entry": price,
            "stop": min(
                c["low"]
                for c in candles[-5:]
            ),
            "compression": None
        }

    if (
        e20 < e60 < e120
        and price < prior_low
    ):

        return {
            "strategy": "C",
            "direction": "SHORT",
            "reason":
                "20根K线向下结构突破",
            "entry": price,
            "stop": max(
                c["high"]
                for c in candles[-5:]
            ),
            "compression": None
        }

    return None


# =========================
# HISTORICAL MA ZONE
# ADVISORY TARGET
# =========================

def find_previous_ma_target(
    candles,
    indicators,
    setup,
    atr
):

    zones = find_compression_zones(
        candles[:-1],
        {
            key: values[:-1]
            for key, values
            in indicators.items()
        }
    )

    current_zone = setup.get(
        "compression"
    )

    entry = setup["entry"]

    direction = setup["direction"]

    candidates = []

    for zone in zones:

        if current_zone is not None:

            if (
                zone["end_index"]
                >= current_zone["start_index"]
            ):

                continue

        if direction == "LONG":

            target = (
                zone["low"]
                - STOP_BUFFER_ATR * atr
            )

            if target > entry:

                candidates.append(target)

        else:

            target = (
                zone["high"]
                + STOP_BUFFER_ATR * atr
            )

            if 0 < target < entry:

                candidates.append(target)

    if not candidates:

        return None

    if direction == "LONG":

        return min(candidates)

    return max(candidates)


# =========================
# V3.5 ABC RISK PLAN
# =========================

def build_abc_signal(
    symbol,
    candles,
    indicators,
    setup,
    volume_ratio,
    atr
):

    if setup is None:

        return None

    strategy = setup["strategy"]

    direction = setup["direction"]

    entry = setup["entry"]

    stop = setup["stop"]

    if not all(
        math.isfinite(v)
        and v > 0
        for v in (
            entry,
            stop,
            atr
        )
    ):

        print("INVALID ABC PRICES")

        return None

    if direction == "LONG":

        if stop >= entry:

            return None

    elif direction == "SHORT":

        if stop <= entry:

            return None

    else:

        return None

    required_rr = {
        "A": A_MIN_RR,
        "B": B_MIN_RR,
        "C": C_MIN_RR
    }[strategy]

    stop_distance = abs(
        entry - stop
    )

    cost_distance = entry * (
        ENTRY_FEE
        + EXIT_FEE
        + 2 * SLIPPAGE
    )

    execution_warning = None

    if stop_distance < cost_distance:

        execution_warning = (
            "止损距离小于预计交易成本"
        )

    if stop_distance < atr:

        print(
            "ABC WARNING: STOP BELOW 1 ATR"
        )

    try:

        plan = build_risk_plan(
            entry=entry,
            stop=stop,
            direction=direction,
            risk_budget=ABC_RESEARCH_RISK,
            max_notional=CAPITAL,
            required_rr=required_rr
        )

    except ValueError as error:

        print(
            "ABC RISK PLAN REJECTED:",
            str(error)
        )

        return None

    if (
        plan["notional"] < 5
        or plan["net_rr"]
        < required_rr - 1e-9
    ):

        return None

    ma_target = find_previous_ma_target(
        candles,
        indicators,
        setup,
        atr
    )

    last = candles[-1]

    signal = {
        "version": VERSION,
        "symbol": symbol,
        "strategy": strategy,
        "reason": setup["reason"],
        "direction": direction,
        "entry": entry,
        "stop": stop,
        "target": plan["target"],
        "quantity": plan["quantity"],
        "notional": plan["notional"],
        "estimated_loss":
            plan["estimated_loss"],
        "estimated_cost":
            plan["estimated_cost"],
        "net_profit": plan["net_profit"],
        "net_rr": plan["net_rr"],
        "required_rr": required_rr,
        "volume_ratio": volume_ratio,
        "volume_filter_mode": (
            "REQUIRED"
            if strategy == "C"
            else "ADVISORY"
        ),
        "ema_spread": ma_spread(
            candles,
            indicators,
            len(candles) - 1
        ),
        "compression":
            setup.get("compression"),
        "market_atr": atr,
        "previous_ma_target": ma_target,
        "execution_warning":
            execution_warning,
        "research_only": True,
        "candle_time":
            last["time"] + CANDLE_MS,
        "timeframe": "15m",
        "max_age_ms": CANDLE_MS,
        "signal_id": (
            f"{symbol}-V35-"
            f"{strategy}-"
            f"{last['time']}-"
            f"{direction}"
        )
    }

    print(
        "ABC RESEARCH CANDIDATE:",
        strategy,
        direction
    )

    print("ENTRY:", entry)
    print("STOP:", stop)
    print("TARGET:", plan["target"])
    print("NET RR:", plan["net_rr"])
    print("VOLUME RATIO:", volume_ratio)
    print("PREVIOUS MA TARGET:", ma_target)

    return signal


# =========================
# ABC RESEARCH ENGINE
# =========================

def analyze_abc_all(symbol, candles):

    if len(candles) < 150:

        return []

    indicators = calculate_dual_ma(
        candles
    )

    atr_values = atr_series(
        candles
    )

    atr = atr_values[-1]

    if atr is None or atr <= 0:

        return []

    last = candles[-1]

    volume_average = (
        sum(
            c["volume"]
            for c in candles[-21:-1]
        ) / 20
    )

    volume_ratio = (
        last["volume"] / volume_average
        if volume_average > 0
        else 0.0
    )

    print(f"\nSYMBOL: {symbol}")

    print("VERSION:", VERSION)

    print("CLOSE:", last["close"])

    for key, values in indicators.items():

        print(
            key.upper(),
            values[-1]
        )

    print(
        "SIX MA SPREAD:",
        ma_spread(
            candles,
            indicators,
            len(candles) - 1
        )
    )

    print(
        "DUAL MA TREND:",
        dual_trend(
            indicators,
            len(candles) - 1
        )
    )

    print(
        "VOLUME RATIO:",
        round(volume_ratio, 3)
    )

    a_setup, b_setup, zone = (
        find_dual_ma_setups(
            candles,
            indicators,
            atr_values
        )
    )

    print(
        "COMPRESSION ZONE:",
        zone
    )

    
    c_setup = None

    if C_STRATEGY_ENABLED:

        c_setup = find_bos_setup(
            candles,
            indicators,
            volume_ratio
        )

    else:

        print("STRATEGY C: DISABLED")


    results = []

    for setup in (
        a_setup,
        b_setup,
        c_setup
    ):

        signal = build_abc_signal(
            symbol,
            candles,
            indicators,
            setup,
            volume_ratio,
            atr
        )

        if signal is not None:

            results.append(signal)

    print(
        "ABC RAW CANDIDATES:",
        len(results)
    )

    if not results:

        print("DECISION: NO ABC SIGNAL")

    return results


def analyze_abc(symbol, candles):

    signals = analyze_abc_all(
        symbol,
        candles
    )

    if not signals:

        return None

    return signals[0]


ABC_ANALYZE_SIGNAL = analyze_abc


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

    minutes = (
        now.hour * 60 + now.minute
    )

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
        session_open
        + timedelta(minutes=5)
    )

    session_end = (
        session_open
        + timedelta(minutes=90)
    )

    if now_ny.weekday() >= 5:

        return None

    if not (
        range_end <= now_ny < session_end
    ):

        return None

    return {
        "open": session_open,
        "range_end": range_end,
        "end": session_end
    }


# =========================
# PREVIOUS SESSION LEVELS
# =========================

def get_previous_ny_levels(
    symbol,
    session
):

    previous_day = (
        session["open"]
        - timedelta(days=1)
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
        previous_open.timestamp()
        * 1000
    )

    end_ms = int(
        previous_close.timestamp()
        * 1000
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
# ORB REVALIDATION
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

    print(
        f"\nORB V{VERSION} SCAN: {symbol}"
    )

    print(
        "NEW YORK:",
        datetime.now(NY_TZ).isoformat()
    )

    print(
        "GERMANY:",
        datetime.now(DE_TZ).isoformat()
    )

    opening_ms = int(
        session["open"].timestamp()
        * 1000
    )

    range_end_ms = int(
        session["range_end"].timestamp()
        * 1000
    )

    session_end_ms = int(
        session["end"].timestamp()
        * 1000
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
        and c["time"] + 60000
        <= session_end_ms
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

    
    # D1: Original retest breakout

    d1_setup = detect_setup(
        session_candles,
        orb_high,
        orb_low
    )

    d1_setup["variant"] = "D1"

    # D2: Quantitative momentum breakout

    d2_setup = detect_momentum_setup(
        candles=candles_1m,
        orb_high=orb_high,
        orb_low=orb_low,
        range_end_ms=range_end_ms,
        session_end_ms=session_end_ms
    )

    print("D1 STATUS:", d1_setup["status"])
    print("D2 STATUS:", d2_setup["status"])

    confirmed_setups = [
        candidate
        for candidate in (d1_setup, d2_setup)
        if candidate["status"] == "CONFIRMED"
        and orb_signal_is_fresh(
            candidate["candle_time"]
        )
        and revalidate_orb_setup(
            candidate,
            candles_1m,
            orb_high,
            orb_low
        )
    ]

    if confirmed_setups:

        confirmed_setups.sort(
            key=lambda candidate: (
                candidate["candle_time"],
                0 if candidate["variant"] == "D1" else 1
            )
        )

        setup = confirmed_setups[0]

        print(
            "ORB SELECTED VARIANT:",
            setup["variant"]
        )

    else:

        setup = {
            "status": (
                f"D1: {d1_setup['status']} | "
                f"D2: {d2_setup['status']}"
            ),
            "false_breakouts": d1_setup.get(
                "false_breakouts", 0
            )
        }


    set_orb_status(
        symbol,
        setup["status"]
    )

    print(
        "FALSE BREAKOUTS:",
        setup.get(
            "false_breakouts",
            0
        )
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

    # ORB risk plan unchanged.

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

    # Volume remains advisory.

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

    # PDH / PDL.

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

    # Recheck signal after API.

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

    latest_close_time = (
        candles_1m[-1]["time"]
        + 60000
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


       
    if setup.get("variant") == "D2":

        reason = (
            "ORB向上数学动量突破"
            if direction == "LONG"
            else "ORB向下数学动量突破"
        )

    else:

        reason = (
            "ORB向上突破回踩及价格行为确认"
            if direction == "LONG"
            else "ORB向下突破反抽及价格行为确认"
        )


   
    signal = {
        "version": VERSION,
        "symbol": symbol,
        "strategy": "D",

        "variant": setup.get(
            "variant", "D1"
        ),

        "breakout_score": setup.get(
            "breakout_score"
        ),

        "breakout_strength": setup.get(
            "breakout_strength"
        ),

        "directional_efficiency": setup.get(
            "directional_efficiency"
        ),

        "standardized_momentum": setup.get(
            "standardized_momentum"
        ),

        "breakout_atr": setup.get(
            "breakout_atr"
        ),

        "baseline_sigma": setup.get(
            "baseline_sigma"
        ),

        "confirmation_bars": setup.get(
            "confirmation_bars"
        ),

        "body_ratio": setup.get(
            "body_ratio"
        ),

        "reason": reason,
        "direction": direction,
        "entry": plan["entry"],
        "stop": plan["stop"],
        "target": plan["target"],
        "quantity": plan["quantity"],
        "notional": plan["notional"],
        "estimated_loss":
            plan["estimated_loss"],
        "estimated_cost":
            plan["estimated_cost"],
        "net_profit":
            plan["net_profit"],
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
        "breakout_time":
            setup["breakout_time"],
        "false_breakouts":
            setup["false_breakouts"],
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
    print(
        "REFERENCE TARGET:",
        signal["target"]
    )
    print(
        "REFERENCE NET RR:",
        signal["net_rr"]
    )
    print(
        "SIGNAL AGE MS:",
        current_ms() - candle_time
    )

    return signal


# =========================
# ORB MARKET FILTER
# =========================

def analyze_filtered_orb(
    symbol,
    candles
):

    set_orb_status(
        symbol,
        orb_session_status()
    )

    if orb_session() is None:

        return None

    try:

        orb_signal = analyze_orb(
            symbol
        )

        if orb_signal is None:

            return None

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

    return None


# =========================
# ABC MARKET SPACE RESEARCH
# =========================

def annotate_abc_market_space(
    signal,
    candles
):

    market_candles = [
        c for c in candles
        if c["time"] + CANDLE_MS
        <= signal["candle_time"]
    ]

    result = dict(signal)

    try:

        filtered = apply_market_filter(
            dict(signal),
            market_candles
        )

        if filtered is None:

            result["legacy_market_status"] = (
                "REJECTED"
            )

        else:

            result["legacy_market_status"] = (
                "PASSED"
            )

            result["legacy_market_target"] = (
                filtered.get("market_target")
            )

            result["legacy_market_rr"] = (
                filtered.get("market_rr")
            )

    except Exception as error:

        result["legacy_market_status"] = (
            "UNAVAILABLE"
        )

        print(
            "ABC MARKET REFERENCE FAILED:",
            type(error).__name__,
            str(error)
        )

    return result


# =========================
# EXECUTION COMPATIBILITY
# =========================


def analyze_signal(symbol, candles):

    orb_signal = analyze_filtered_orb(
        symbol,
        candles
    )

    if orb_signal is not None:

        return orb_signal

    abc_signals = analyze_abc_all(
        symbol,
        candles
    )

    candidates = []

    for signal in abc_signals:

        annotated = annotate_abc_market_space(
            signal,
            candles
        )

        print(
            "ABC CANDIDATE:",
            json.dumps(
                annotated,
                ensure_ascii=False
            )
        )

        if ABC_RESEARCH_ONLY:

            continue

        strategy = annotated["strategy"]

        if strategy not in ("A", "B", "C"):

            continue

        candidate = dict(annotated)

        if strategy in ("A", "B"):

            candidate["management_mode"] = "AB_FIXED"
            candidate["fixed_rr"] = 3.0
            candidate["market_space_mode"] = "ADVISORY"

        
        elif strategy == "C":

            candidate["management_mode"] = "ABC_DYNAMIC"
            candidate["market_space_mode"] = "ADVISORY"

            print("C MARKET SPACE: ADVISORY")

            print(
                "MARKET STATUS:",
                candidate.get("legacy_market_status")
            )

            print(
                "MARKET REFERENCE TARGET:",
                candidate.get("legacy_market_target")
            )

            print(
                "MARKET REFERENCE RR:",
                candidate.get("legacy_market_rr")
            )


        candidate["research_only"] = False
        candidate["execution_allowed"] = True

        candidates.append(candidate)

    if ABC_RESEARCH_ONLY:

        print("ABC RESEARCH MODE ACTIVE")
        return None

    if not candidates:

        print("NO ABC EXECUTION CANDIDATES")
        return None

    priority = {
        "A": 0,
        "B": 1,
        "C": 2
    }

    candidates.sort(
        key=lambda s: priority[s["strategy"]]
    )

    selected = candidates[0]

    print("ABC EXECUTION CANDIDATE")
    print("STRATEGY:", selected["strategy"])
    print("SYMBOL:", selected["symbol"])
    print("DIRECTION:", selected["direction"])
    print("ENTRY:", selected["entry"])
    print("STOP:", selected["stop"])
    print("TARGET:", selected["target"])
    print("NET RR:", selected["net_rr"])
    print(
        "MANAGEMENT MODE:",
        selected["management_mode"]
    )

    return selected



# =========================
# MONITOR RESEARCH ENGINE
# =========================

def analyze_monitor_signals(
    symbol,
    candles
):

    results = []

    orb_signal = analyze_filtered_orb(
        symbol,
        candles
    )

    if orb_signal is not None:

        results.append(orb_signal)

    abc_signals = analyze_abc_all(
        symbol,
        candles
    )

    for signal in abc_signals:

        annotated = annotate_abc_market_space(
            signal,
            candles
        )

        results.append(annotated)

    return results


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

    is_orb = (
        signal["strategy"] == "D"
    )

    strategy_name = (
        "ORB 1m"
        if is_orb
        else "双均线研究 15m"
    )

    spread = signal.get(
        "ema_spread"
    )

    spread_text = (
        f"{spread * 100:.4f}%"
        if spread is not None
        else "N/A"
    )

    message = (
        f"📊 Bitget {strategy_name} "
        f"V{VERSION}\n\n"
        f"币种：{signal['symbol']}\n"
               f"策略：{signal.get('variant', signal['strategy'])}\n"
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
            "市场结构目标："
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
            "\n===== ABC V3.5研究 =====\n"
            "状态：仅记录候选，不自动开仓\n"
            f"六均线距离：{spread_text}\n"
            f"固定赔率参考止盈：{signal['target']:.6f}\n"
            f"预计净利润：{signal['net_profit']:.2f} U\n"
            f"预计净盈亏比：1:{signal['net_rr']:.2f}\n"
            f"ATR：{signal['market_atr']:.6f}\n"
        )

        if signal["strategy"] == "C":

            message += (
                "成交量：保留原C策略过滤\n"
            )

        else:

            message += (
                "成交量：仅参考\n"
            )

        compression = signal.get(
            "compression"
        )

        if compression is not None:

            message += (
                "\n===== 均线密集区 =====\n"
                f"上边界：{compression['high']:.6f}\n"
                f"下边界：{compression['low']:.6f}\n"
                f"密集K线数：{compression['bars']}\n"
            )

        message += (
            "\n===== 历史盈利空间 =====\n"
            "历史均线密集目标："
            f"{format_optional_price(signal.get('previous_ma_target'))}\n"
            "旧市场空间检查："
            f"{signal.get('legacy_market_status', 'N/A')}\n"
            "旧结构参考目标："
            f"{format_optional_price(signal.get('legacy_market_target'))}\n"
        )

        legacy_rr = signal.get(
            "legacy_market_rr"
        )

        if legacy_rr is not None:

            message += (
                f"旧结构参考RR：{legacy_rr:.2f}R\n"
            )

        if signal.get(
            "execution_warning"
        ):

            message += (
                "\n⚠️ "
                + signal["execution_warning"]
                + "\n"
            )

        message += (
            "\n固定赔率为理论目标，"
            "不代表市场一定具备对应空间。\n"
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

    
    if signal.get("variant") == "D2":

        message += (
            "\n===== D2数学突破模型 =====\n"
            f"综合评分：{signal.get('breakout_score')}/100\n"
            f"突破强度：{signal.get('breakout_strength')} ATR\n"
            f"方向效率：{signal.get('directional_efficiency')}\n"
            f"标准化动量：{signal.get('standardized_momentum')}\n"
            f"确认K线数量：{signal.get('confirmation_bars')}\n"
            "无需回踩确认\n"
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

    print(
        "STRATEGY VERSION:",
        VERSION
    )

    print("MODE:", mode)
    print("SYMBOLS:", symbols)
    print(
        "ABC RESEARCH ONLY:",
        ABC_RESEARCH_ONLY
    )

    failures = []

    for symbol in symbols:

        try:

            candles = get_candles(
                symbol
            )

            print(
                f"DATA SUCCESS: {symbol}, "
                f"{len(candles)} closed candles"
            )

            signals = analyze_monitor_signals(
                symbol,
                candles
            )

            if signals:

                for signal in signals:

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
                        last["time"]
                        + CANDLE_MS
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
                    "当前策略配置：\n"
                    "A. 六均线密集突破站稳\n"
                    "B. 密集突破后首次回踩20均线\n"
                    "C. 已暂停\n"
                    "D1. ORB突破回踩确认\n"
                    "D2. ORB数学动量突破\n\n"
                    "D2评分门槛：60分\n"
                    "D2确认窗口：2—5分钟\n"
                    "D2无需回踩\n\n"
                    f"ORB检测状态：{get_orb_status(symbol)}"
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
