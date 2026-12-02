import math

from risk import (
    ENTRY_FEE,
    EXIT_FEE,
    SLIPPAGE,
    risk_per_unit,
    calculate_rr
)


# =========================
# ENTRY GUARD SETTINGS
# =========================

MIN_STOP_ATR = 1.0

MIN_STOP_COST_MULTIPLIER = 1.0

MAX_ENTRY_DRIFT_ATR = 0.25

MAX_ENTRY_DRIFT_STOP_RATIO = 0.25

MAX_SPREAD_RATIO = 0.001

MAX_QUOTE_AGE_MS = 3000


# =========================
# LIVE ENTRY VALIDATION
# =========================

def validate_entry(
    direction,
    planned_entry,
    stop,
    atr,
    bid,
    ask,
    quote_age_ms
):

    try:

        planned_entry = float(planned_entry)
        stop = float(stop)
        atr = float(atr)
        bid = float(bid)
        ask = float(ask)
        quote_age_ms = float(quote_age_ms)

        values = (
            planned_entry,
            stop,
            atr,
            bid,
            ask
        )

        if not all(
            math.isfinite(v) and v > 0
            for v in values
        ):
            return False, "Invalid market data"

        if not math.isfinite(quote_age_ms):
            return False, "Invalid quote age"

        if not 0 <= quote_age_ms <= MAX_QUOTE_AGE_MS:
            return False, "Stale market quote"

        if ask < bid:
            return False, "Invalid bid ask spread"

        if direction == "LONG":

            if stop >= planned_entry:
                return False, "Invalid LONG stop"

            live_entry = ask

            if stop >= bid:
                return False, "LONG stop already crossed"

            live_stop_distance = bid - stop

        elif direction == "SHORT":

            if stop <= planned_entry:
                return False, "Invalid SHORT stop"

            live_entry = bid

            if stop <= ask:
                return False, "SHORT stop already crossed"

            live_stop_distance = stop - ask

        else:

            return False, "Invalid direction"

        midpoint = (bid + ask) / 2

        spread_ratio = (ask - bid) / midpoint

        if spread_ratio > MAX_SPREAD_RATIO:
            return False, "Spread too wide"

        planned_stop_distance = abs(
            planned_entry - stop
        )

        entry_drift = abs(
            live_entry - planned_entry
        )

        max_drift = min(
            atr * MAX_ENTRY_DRIFT_ATR,
            planned_stop_distance
            * MAX_ENTRY_DRIFT_STOP_RATIO
        )

        if entry_drift > max_drift:
            return False, (
                f"Entry drift too large: "
                f"{entry_drift:.8f} > "
                f"{max_drift:.8f}"
            )

        estimated_cost_distance = (
            live_entry
            * (
                ENTRY_FEE
                + EXIT_FEE
                + 2 * SLIPPAGE
            )
        )

        minimum_stop_distance = max(
            atr * MIN_STOP_ATR,
            estimated_cost_distance
            * MIN_STOP_COST_MULTIPLIER
        )

        if live_stop_distance < minimum_stop_distance:
            return False, (
                f"Stop distance too small: "
                f"{live_stop_distance:.8f} < "
                f"{minimum_stop_distance:.8f}"
            )

        return True, "Live entry approved"

    except (ValueError, TypeError, OverflowError) as error:

        return False, f"Entry validation error: {error}"


# =========================
# ACTUAL FILL VALIDATION
# =========================

def validate_fill(
    direction,
    planned_entry,
    fill_price,
    stop,
    target,
    quantity,
    risk_budget,
    atr,
    required_rr
):

    try:

        planned_entry = float(planned_entry)
        fill_price = float(fill_price)
        stop = float(stop)
        target = float(target)
        quantity = float(quantity)
        risk_budget = float(risk_budget)
        atr = float(atr)
        required_rr = float(required_rr)

        values = (
            planned_entry,
            fill_price,
            stop,
            target,
            quantity,
            risk_budget,
            atr,
            required_rr
        )

        if not all(
            math.isfinite(v) and v > 0
            for v in values
        ):
            return False, "Invalid fill data"

        if direction == "LONG":

            if not stop < planned_entry < target:
                return False, "Invalid planned LONG prices"

            if not stop < fill_price < target:
                return False, "Invalid LONG fill prices"

        elif direction == "SHORT":

            if not target < planned_entry < stop:
                return False, "Invalid planned SHORT prices"

            if not target < fill_price < stop:
                return False, "Invalid SHORT fill prices"

        else:

            return False, "Invalid direction"

        planned_stop_distance = abs(
            planned_entry - stop
        )

        fill_drift = abs(
            fill_price - planned_entry
        )

        max_drift = min(
            atr * MAX_ENTRY_DRIFT_ATR,
            planned_stop_distance
            * MAX_ENTRY_DRIFT_STOP_RATIO
        )

        if fill_drift > max_drift:
            return False, (
                f"Fill drift too large: "
                f"{fill_drift:.8f} > "
                f"{max_drift:.8f}"
            )

        actual_stop_distance = abs(
            fill_price - stop
        )

        estimated_cost_distance = (
            fill_price
            * (
                ENTRY_FEE
                + EXIT_FEE
                + 2 * SLIPPAGE
            )
        )

        minimum_stop_distance = max(
            atr * MIN_STOP_ATR,
            estimated_cost_distance
            * MIN_STOP_COST_MULTIPLIER
        )

        if actual_stop_distance < minimum_stop_distance:
            return False, (
                f"Filled stop distance too small: "
                f"{actual_stop_distance:.8f} < "
                f"{minimum_stop_distance:.8f}"
            )

        actual_risk = (
            quantity
            * risk_per_unit(fill_price, stop)
        )

        if not math.isfinite(actual_risk):
            return False, "Invalid actual risk"

        if actual_risk > risk_budget + 1e-8:
            return False, (
                f"Actual risk exceeds budget: "
                f"{actual_risk:.4f} > "
                f"{risk_budget:.4f}"
            )

        actual_rr = calculate_rr(
            fill_price,
            stop,
            target,
            direction
        )

        if not math.isfinite(actual_rr):
            return False, "Invalid actual RR"

        if actual_rr + 1e-9 < required_rr:
            return False, (
                f"Actual RR too low: "
                f"{actual_rr:.4f} < "
                f"{required_rr:.4f}"
            )

        return True, "Actual fill approved"

    except (ValueError, TypeError, OverflowError) as error:

        return False, f"Fill validation error: {error}"
