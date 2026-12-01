
import math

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
