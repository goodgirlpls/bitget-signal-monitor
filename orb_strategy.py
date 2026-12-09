
import math
import statistics

from risk import (
    ORB_MIN_RR,
    build_risk_plan
)


# =========================
# ORB V3.3 SETTINGS
# =========================

VERSION = "3.3"

CANDLE_MS = 60000

RETEST_TOLERANCE = 0.001
STOP_BUFFER = 0.0005

MAX_RETEST_BARS = 20
MAX_FALSE_BREAKOUTS = 3

MIN_BODY_RATIO = 0.35
MIN_CLOSE_STRENGTH = 0.60

# =========================
# ORB V4.0 - D2 SETTINGS
# =========================

D2_ENABLED = True

D2_ATR_PERIOD = 20
D2_VOLATILITY_PERIOD = 20

D2_MIN_CONFIRM_BARS = 2
D2_MAX_CONFIRM_BARS = 5

D2_STRENGTH_WEIGHT = 0.50
D2_EFFICIENCY_WEIGHT = 0.30
D2_MOMENTUM_WEIGHT = 0.20

D2_MIN_SCORE = 60.0
D2_MAX_BREAKOUT_ATR = 3.0
D2_STOP_BUFFER_ATR = 0.15

D2_SIGNAL_MAX_AGE_MS = 120000



# =========================
# PREVIOUS SESSION LEVELS
# =========================

def previous_session_levels(
    candles,
    session_start_ms,
    session_end_ms,
    interval_ms=900000
):

    expected = list(range(
        session_start_ms,
        session_end_ms,
        interval_ms
    ))

    selected = sorted(
        [
            c for c in candles
            if session_start_ms <= c["time"]
            and c["time"] + interval_ms
            <= session_end_ms
        ],
        key=lambda c: c["time"]
    )

    if not expected or [
        c["time"] for c in selected
    ] != expected:
        raise ValueError(
            "Incomplete previous session data"
        )

    return {
        "pdh": max(c["high"] for c in selected),
        "pdl": min(c["low"] for c in selected)
    }


# =========================
# OPENING RANGE
# =========================

def opening_range(candles, opening_ms):

    selected = sorted(
        [
            c for c in candles
            if opening_ms <= c["time"]
            < opening_ms + 300000
        ],
        key=lambda c: c["time"]
    )

    expected = [
        opening_ms + i * CANDLE_MS
        for i in range(5)
    ]

    if [
        c["time"] for c in selected
    ] != expected:
        raise ValueError(
            "Incomplete opening range"
        )

    return {
        "high": max(c["high"] for c in selected),
        "low": min(c["low"] for c in selected)
    }


# =========================
# PRICE ACTION
# =========================

def price_action(candle, direction):

    high = candle["high"]
    low = candle["low"]
    open_price = candle["open"]
    close = candle["close"]

    spread = high - low

    if spread <= 0:
        return False

    body = abs(close - open_price)
    body_ratio = body / spread

    if direction == "LONG":

        close_strength = (
            close - low
        ) / spread

        lower_wick = (
            min(open_price, close) - low
        )

        strong_body = (
            body_ratio >= MIN_BODY_RATIO
        )

        rejection = (
            lower_wick >= body
            and body_ratio >= 0.15
        )

        return (
            close > open_price
            and close_strength >= MIN_CLOSE_STRENGTH
            and (strong_body or rejection)
        )

    if direction == "SHORT":

        close_strength = (
            high - close
        ) / spread

        upper_wick = (
            high - max(open_price, close)
        )

        strong_body = (
            body_ratio >= MIN_BODY_RATIO
        )

        rejection = (
            upper_wick >= body
            and body_ratio >= 0.15
        )

        return (
            close < open_price
            and close_strength >= MIN_CLOSE_STRENGTH
            and (strong_body or rejection)
        )

    return False


# =========================
# BREAKOUT STATE MACHINE
# =========================

def detect_setup(candles, orb_high, orb_low):

    if orb_high <= orb_low:
        raise ValueError("Invalid opening range")

    direction = None
    breakout_index = None
    false_breakouts = 0

    retest_seen = False
    structure_stop = None

    previous_close = None
    recent_signal = None

    for i, candle in enumerate(candles):

        close = candle["close"]

        # Revalidate a recent confirmation.
        if recent_signal is not None:

            signal_direction = recent_signal["direction"]

            if signal_direction == "LONG":

                invalid_signal = (
                    close <= orb_high
                    or candle["low"] <= recent_signal["stop"]
                )

            else:

                invalid_signal = (
                    close >= orb_low
                    or candle["high"] >= recent_signal["stop"]
                )

            if invalid_signal:
                recent_signal = None

        if direction is not None:

            boundary = (
                orb_high
                if direction == "LONG"
                else orb_low
            )

            tolerance = (
                boundary * RETEST_TOLERANCE
            )

            invalidated = (
                direction == "LONG"
                and close < orb_high - tolerance
            ) or (
                direction == "SHORT"
                and close > orb_low + tolerance
            )

            expired = (
                i - breakout_index
                > MAX_RETEST_BARS
            )

            if invalidated or expired:

                if invalidated:
                    false_breakouts += 1

                print(
                    "ORB SETUP RESET:",
                    "INVALIDATED"
                    if invalidated
                    else "EXPIRED"
                )

                direction = None
                breakout_index = None
                retest_seen = False
                structure_stop = None

        if false_breakouts >= MAX_FALSE_BREAKOUTS:

            return {
                "status": "CHOPPY MARKET",
                "false_breakouts": false_breakouts
            }

        if direction is None:

            if (
                close > orb_high
                and (
                    previous_close is None
                    or previous_close <= orb_high
                )
                and candle["close"] > candle["open"]
            ):

                direction = "LONG"
                breakout_index = i

            elif (
                close < orb_low
                and (
                    previous_close is None
                    or previous_close >= orb_low
                )
                and candle["close"] < candle["open"]
            ):

                direction = "SHORT"
                breakout_index = i

            previous_close = close
            continue

        boundary = (
            orb_high
            if direction == "LONG"
            else orb_low
        )

        tolerance = (
            boundary * RETEST_TOLERANCE
        )

        if direction == "LONG":

            touched = (
                candle["low"]
                <= orb_high + tolerance
            )

            if touched:
                retest_seen = True

            if retest_seen:

                structure_stop = (
                    candle["low"]
                    if structure_stop is None
                    else min(
                        structure_stop,
                        candle["low"]
                    )
                )

            confirmed = (
                retest_seen
                and close > orb_high
                and price_action(candle, "LONG")
            )

        else:

            touched = (
                candle["high"]
                >= orb_low - tolerance
            )

            if touched:
                retest_seen = True

            if retest_seen:

                structure_stop = (
                    candle["high"]
                    if structure_stop is None
                    else max(
                        structure_stop,
                        candle["high"]
                    )
                )

            confirmed = (
                retest_seen
                and close < orb_low
                and price_action(candle, "SHORT")
            )

        if confirmed:

            stop_buffer = boundary * STOP_BUFFER

            stop = (
                structure_stop - stop_buffer
                if direction == "LONG"
                else structure_stop + stop_buffer
            )

            valid_stop = (
                direction == "LONG"
                and 0 < stop < close
            ) or (
                direction == "SHORT"
                and stop > close
            )

            if valid_stop and i >= len(candles) - 2:

                recent_signal = {
                    "status": "CONFIRMED",
                    "direction": direction,
                    "entry": close,
                    "stop": stop,
                    "breakout_time": candles[
                        breakout_index
                    ]["time"],
                    "candle_time": (
                        candle["time"] + CANDLE_MS
                    ),
                    "false_breakouts": false_breakouts
                }

            direction = None
            breakout_index = None
            retest_seen = False
            structure_stop = None

        previous_close = close

    if recent_signal is not None:

        return recent_signal

    return {
        "status": (
            "WAITING FOR BREAKOUT"
            if direction is None
            else "WAITING FOR CONFIRMATION"
            if retest_seen
            else "WAITING FOR RETEST"
        ),
        "direction": direction,
        "false_breakouts": false_breakouts
    }


# =========================
# RISK PLAN
# =========================

def build_orb_plan(
    setup,
    risk_budget,
    max_notional
):

    if setup["status"] != "CONFIRMED":
        return None

    entry = setup["entry"]
    stop = setup["stop"]
    direction = setup["direction"]

    if not all(
        math.isfinite(v) and v > 0
        for v in (entry, stop)
    ):
        return None

    try:

        return build_risk_plan(
            entry=entry,
            stop=stop,
            direction=direction,
            risk_budget=risk_budget,
            max_notional=max_notional,
            required_rr=ORB_MIN_RR
        )

    except ValueError as error:

        print(
            "ORB RISK REJECTED:",
            str(error)
        )

        return None


# =========================
# ORB V4.0 - D2
# QUANTITATIVE MOMENTUM BREAKOUT
# =========================

def d2_clip(value):

    return max(0.0, min(1.0, value))


def d2_baseline(candles, breakout_index):

    required = max(
        D2_ATR_PERIOD,
        D2_VOLATILITY_PERIOD
    ) + 1

    if breakout_index < required:
        return None

    history = candles[
        breakout_index - required:
        breakout_index
    ]

    true_ranges = []
    returns = []

    for i in range(1, len(history)):

        candle = history[i]
        previous_close = history[i - 1]["close"]

        if previous_close <= 0 or candle["close"] <= 0:
            return None

        tr = max(
            candle["high"] - candle["low"],
            abs(candle["high"] - previous_close),
            abs(candle["low"] - previous_close)
        )

        true_ranges.append(tr)

        returns.append(
            math.log(
                candle["close"] / previous_close
            )
        )

    atr = statistics.mean(
        true_ranges[-D2_ATR_PERIOD:]
    )

    sigma = statistics.pstdev(
        returns[-D2_VOLATILITY_PERIOD:]
    )

    if (
        not math.isfinite(atr)
        or not math.isfinite(sigma)
        or atr <= 0
        or sigma <= 0
    ):
        return None

    return {
        "atr": atr,
        "sigma": sigma,
        "previous_close": history[-1]["close"]
    }


# =========================
# D2 MATHEMATICAL SCORE
# =========================

def calculate_d2_score(
    event_candles,
    baseline,
    direction,
    boundary
):

    sign = (
        1.0
        if direction == "LONG"
        else -1.0
    )

    atr = baseline["atr"]
    sigma = baseline["sigma"]

    closes = [
        baseline["previous_close"]
    ] + [
        c["close"]
        for c in event_candles
    ]

    current = closes[-1]

    # 1. Standardized breakout strength

    strength = (
        sign * (current - boundary)
    ) / atr

    # 2. Directional efficiency

    changes = [
        closes[i] - closes[i - 1]
        for i in range(1, len(closes))
    ]

    total_path = sum(
        abs(change)
        for change in changes
    )

    net_movement = sign * (
        current - closes[0]
    )

    efficiency = (
        d2_clip(net_movement / total_path)
        if total_path > 0
        else 0.0
    )

    # 3. Standardized momentum

    n = len(event_candles)

    momentum = (
        sign * math.log(current / closes[0])
    ) / (
        sigma * math.sqrt(n)
    )

    # 4. Combined score

    strength_score = d2_clip(
        strength / 2.0
    )

    momentum_score = d2_clip(
        momentum / 3.0
    )

    score = 100.0 * (
        D2_STRENGTH_WEIGHT * strength_score
        + D2_EFFICIENCY_WEIGHT * efficiency
        + D2_MOMENTUM_WEIGHT * momentum_score
    )

    return {
        "score": score,
        "strength": strength,
        "efficiency": efficiency,
        "momentum": momentum,
        "atr": atr,
        "sigma": sigma,
        "bars": n
    }


# =========================
# D2 ADVISORY DATA
# =========================

def d2_advisory_data(
    candles,
    index
):

    candle = candles[index]

    spread = (
        candle["high"] - candle["low"]
    )

    body_ratio = (
        abs(
            candle["close"] - candle["open"]
        ) / spread
        if spread > 0
        else 0.0
    )

    history = candles[
        max(0, index - 20):index
    ]

    average_volume = (
        sum(
            c.get("volume", 0.0)
            for c in history
        ) / len(history)
        if history
        else 0.0
    )

    volume_ratio = (
        candle.get("volume", 0.0)
        / average_volume
        if average_volume > 0
        else 0.0
    )

    return {
        "body_ratio": body_ratio,
        "volume_ratio": volume_ratio
    }


# =========================
# D2 STATE MACHINE
# =========================

def detect_momentum_setup(
    candles,
    orb_high,
    orb_low,
    range_end_ms,
    session_end_ms
):

    if not D2_ENABLED:

        return {
            "status": "D2 DISABLED"
        }

    if orb_high <= orb_low:
        raise ValueError("Invalid opening range")

    if len(candles) < 22:

        return {
            "status": "D2 INSUFFICIENT DATA"
        }

    if any(
        b["time"] - a["time"] != CANDLE_MS
        for a, b in zip(
            candles,
            candles[1:]
        )
    ):

        return {
            "status": "D2 INCOMPLETE DATA"
        }

    event = None
    recent_signal = None

    previous_close = None

    false_breakouts = 0

    last_status = "D2 WAITING FOR BREAKOUT"

    last_metrics = None

    for i, candle in enumerate(candles):

        close = candle["close"]

        candle_time = (
            candle["time"] + CANDLE_MS
        )

        # Only evaluate entries after
        # the opening range is complete.

        if candle["time"] < range_end_ms:

            previous_close = close
            continue

        if candle_time > session_end_ms:

            break

        # Revalidate a recent signal.

        if recent_signal is not None:

            signal_direction = (
                recent_signal["direction"]
            )

            invalid = (
                signal_direction == "LONG"
                and (
                    close <= orb_high
                    or candle["low"]
                    <= recent_signal["stop"]
                )
            ) or (
                signal_direction == "SHORT"
                and (
                    close >= orb_low
                    or candle["high"]
                    >= recent_signal["stop"]
                )
            )

            if invalid:

                recent_signal = None

        # Start a new breakout event.

        if event is None:

            direction = None

            if (
                previous_close is not None
                and previous_close <= orb_high
                and close > orb_high
            ):

                direction = "LONG"

            elif (
                previous_close is not None
                and previous_close >= orb_low
                and close < orb_low
            ):

                direction = "SHORT"

            if direction is not None:

                baseline = d2_baseline(
                    candles,
                    i
                )

                if baseline is not None:

                    event = {
                        "direction": direction,
                        "start_index": i,
                        "baseline": baseline
                    }

                    last_status = (
                        "D2 OBSERVING BREAKOUT"
                    )

                    last_metrics = None

                else:

                    last_status = (
                        "D2 BASELINE UNAVAILABLE"
                    )

            previous_close = close
            continue

        # Evaluate an existing event.

        direction = event["direction"]

        boundary = (
            orb_high
            if direction == "LONG"
            else orb_low
        )

        invalidated = (
            direction == "LONG"
            and close <= orb_high
        ) or (
            direction == "SHORT"
            and close >= orb_low
        )

        if invalidated:

            false_breakouts += 1

            last_status = (
                "D2 BREAKOUT INVALIDATED"
            )

            event = None
            previous_close = close
            continue

        start = event["start_index"]

        event_candles = candles[
            start:i + 1
        ]

        n = len(event_candles)

        if n > D2_MAX_CONFIRM_BARS:

            last_status = (
                "D2 OBSERVATION EXPIRED"
            )

            event = None
            previous_close = close
            continue

        if n < D2_MIN_CONFIRM_BARS:

            previous_close = close
            continue

        metrics = calculate_d2_score(
            event_candles=event_candles,
            baseline=event["baseline"],
            direction=direction,
            boundary=boundary
        )

        advisory = d2_advisory_data(
            candles,
            i
        )

        last_metrics = {
            **metrics,
            **advisory
        }

        # Prevent excessively late entries.

        if (
            metrics["strength"]
            > D2_MAX_BREAKOUT_ATR
        ):

            last_status = (
                "D2 EXCESSIVE ENTRY DISTANCE"
            )

            event = None
            previous_close = close
            continue

        if metrics["score"] < D2_MIN_SCORE:

            last_status = "D2 SCORE TOO LOW"

            if n >= D2_MAX_CONFIRM_BARS:

                last_status = (
                    "D2 SCORE WINDOW EXPIRED"
                )

                event = None

            previous_close = close
            continue

        # Calculate structural stop.

        buffer = (
            metrics["atr"]
            * D2_STOP_BUFFER_ATR
        )

        if direction == "LONG":

            stop = min(
                boundary,
                min(
                    c["low"]
                    for c in event_candles
                )
            ) - buffer

            valid_stop = (
                0 < stop < close
            )

        else:

            stop = max(
                boundary,
                max(
                    c["high"]
                    for c in event_candles
                )
            ) + buffer

            valid_stop = (
                stop > close
            )

        if not valid_stop:

            last_status = "D2 INVALID STOP"

            event = None
            previous_close = close
            continue

        # Only retain a fresh confirmation.
        # Older events must not be reissued.

        last_status = "D2 CONFIRMED"

        if i >= len(candles) - 2:

            recent_signal = {
                "status": "CONFIRMED",
                "variant": "D2",
                "direction": direction,
                "entry": close,
                "stop": stop,
                "breakout_time": candles[
                    start
                ]["time"],
                "candle_time": candle_time,
                "false_breakouts": false_breakouts,
                "breakout_score": metrics["score"],
                "breakout_strength": metrics["strength"],
                "directional_efficiency":
                    metrics["efficiency"],
                "standardized_momentum":
                    metrics["momentum"],
                "breakout_atr": metrics["atr"],
                "baseline_sigma": metrics["sigma"],
                "confirmation_bars": n,
                "body_ratio": advisory["body_ratio"],
                "volume_ratio":
                    advisory["volume_ratio"]
            }

        # Consume this breakout event.
        # A fresh crossing is required
        # to start another event.

        event = None

        previous_close = close

    if last_metrics is not None:

        print(
            "D2 SCORE:",
            round(last_metrics["score"], 3)
        )

        print(
            "D2 STRENGTH:",
            round(last_metrics["strength"], 3)
        )

        print(
            "D2 EFFICIENCY:",
            round(last_metrics["efficiency"], 3)
        )

        print(
            "D2 MOMENTUM:",
            round(last_metrics["momentum"], 3)
        )

        print(
            "D2 CONFIRMATION BARS:",
            last_metrics["bars"]
        )

        print(
            "D2 VOLUME RATIO:",
            round(
                last_metrics["volume_ratio"],
                3
            )
        )

        print(
            "D2 BODY RATIO:",
            round(
                last_metrics["body_ratio"],
                3
            )
        )

    if recent_signal is not None:

        print("D2 DECISION: CONFIRMED")

        return recent_signal

    if last_status == "D2 CONFIRMED":

        last_status = (
            "D2 HISTORICAL CONFIRMATION"
        )

    print("D2 DECISION:", last_status)

    return {
        "status": last_status,
        "variant": "D2",
        "false_breakouts": false_breakouts,
        "metrics": last_metrics
    }

