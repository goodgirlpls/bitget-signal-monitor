
import math

from risk import (
    MIN_RR,
    ORB_MIN_RR,
    ORB_TP1_R,
    calculate_rr,
    calculate_target,
    risk_per_unit,
    profit_per_unit
)


# =========================
# MARKET SPACE SETTINGS
# =========================

LOOKBACK = 120
PIVOT_LEFT = 3
PIVOT_RIGHT = 3

ATR_PERIOD = 14
ATR_BUFFER = 0.15


# =========================
# ATR
# =========================

def calculate_atr(candles):

    if len(candles) < ATR_PERIOD + 1:
        raise ValueError("Insufficient ATR data")

    true_ranges = []

    for i in range(1, len(candles)):

        current = candles[i]
        previous = candles[i - 1]

        tr = max(
            current["high"] - current["low"],
            abs(current["high"] - previous["close"]),
            abs(current["low"] - previous["close"])
        )

        true_ranges.append(tr)

    atr = sum(
        true_ranges[-ATR_PERIOD:]
    ) / ATR_PERIOD

    if not math.isfinite(atr) or atr <= 0:
        raise ValueError("Invalid ATR")

    return atr


# =========================
# MARKET STRUCTURE
# =========================

def find_structure_levels(candles):

    history = candles[-LOOKBACK:]

    resistance = []
    support = []

    for i in range(
        PIVOT_LEFT,
        len(history) - PIVOT_RIGHT
    ):

        current = history[i]

        neighbors = (
            history[i - PIVOT_LEFT:i]
            + history[i + 1:i + PIVOT_RIGHT + 1]
        )

        high = current["high"]
        low = current["low"]

        if all(
            high > c["high"]
            for c in neighbors
        ):
            resistance.append(high)

        if all(
            low < c["low"]
            for c in neighbors
        ):
            support.append(low)

    return {
        "resistance": sorted(set(resistance)),
        "support": sorted(set(support))
    }


# =========================
# ORB V3.3 MARKET SPACE
# ADVISORY MODE
# =========================

def evaluate_orb_space(signal, candles):

    entry = float(signal["entry"])
    stop = float(signal["stop"])

    direction = signal["direction"]

    if direction not in ("LONG", "SHORT"):
        raise ValueError("Invalid ORB direction")

    if not all(
        math.isfinite(v) and v > 0
        for v in (entry, stop)
    ):
        raise ValueError("Invalid ORB prices")

    if direction == "LONG" and stop >= entry:
        raise ValueError("Invalid LONG stop")

    if direction == "SHORT" and stop <= entry:
        raise ValueError("Invalid SHORT stop")

    # Minimum theoretical reward reference.
    minimum_target = calculate_target(
        entry,
        stop,
        direction,
        ORB_MIN_RR
    )

    # First partial take-profit target.
    tp1_target = calculate_target(
        entry,
        stop,
        direction,
        ORB_TP1_R
    )

    atr = 0.0
    buffer = 0.0

    levels = {
        "resistance": [],
        "support": []
    }

    warnings = []

    if len(candles) >= ATR_PERIOD + 1:

        try:

            atr = calculate_atr(candles)
            buffer = atr * ATR_BUFFER

            levels = find_structure_levels(candles)

        except (ValueError, KeyError, TypeError):

            warnings.append(
                "MARKET STRUCTURE UNAVAILABLE"
            )

    else:

        warnings.append(
            "INSUFFICIENT MARKET DATA"
        )

    # Previous session levels are advisory.
    pdh = None
    pdl = None

    try:

        raw_pdh = float(signal.get("pdh"))
        raw_pdl = float(signal.get("pdl"))

        if (
            math.isfinite(raw_pdh)
            and math.isfinite(raw_pdl)
            and raw_pdh > raw_pdl > 0
        ):

            pdh = raw_pdh
            pdl = raw_pdl

        else:

            warnings.append(
                "INVALID PDH OR PDL"
            )

    except (ValueError, TypeError):

        warnings.append(
            "PDH OR PDL UNAVAILABLE"
        )

    obstacle = None
    obstacle_type = "NONE"

    reference_target = None
    reference_rr = None

    # Find nearest market obstacle.
    if direction == "LONG":

        obstacles = [
            (level, "RESISTANCE")
            for level in levels["resistance"]
            if level > entry
        ]

        if pdh is not None and pdh > entry:
            obstacles.append((pdh, "PDH"))

        if obstacles:

            obstacle, obstacle_type = min(
                obstacles,
                key=lambda item: item[0]
            )

            candidate = obstacle - buffer

            if candidate > entry:
                reference_target = candidate

            else:
                warnings.append(
                    "RESISTANCE TOO CLOSE"
                )

    else:

        obstacles = [
            (level, "SUPPORT")
            for level in levels["support"]
            if 0 < level < entry
        ]

        if pdl is not None and pdl < entry:
            obstacles.append((pdl, "PDL"))

        if obstacles:

            obstacle, obstacle_type = max(
                obstacles,
                key=lambda item: item[0]
            )

            candidate = obstacle + buffer

            if 0 < candidate < entry:
                reference_target = candidate

            else:
                warnings.append(
                    "SUPPORT TOO CLOSE"
                )

    # Calculate actual structural reference RR.
    if reference_target is not None:

        reference_rr = calculate_rr(
            entry,
            stop,
            reference_target,
            direction
        )

        if reference_rr + 1e-9 < ORB_MIN_RR:

            warnings.append(
                "LIMITED STRUCTURAL PROFIT SPACE"
            )

    elif obstacle is None:

        warnings.append(
            "NO CONFIRMED MARKET OBSTACLE"
        )

    # Theoretical TP1 reward is not evidence
    # of available market profit space.
    planned_rr = calculate_rr(
        entry,
        stop,
        tp1_target,
        direction
    )

    approved = (
        planned_rr + 1e-9 >= ORB_MIN_RR
    )

    return {
        "approved": approved,

        "reason": (
            "ORB ADVISORY MODE APPROVED"
            if approved
            else "INVALID ORB RISK PLAN"
        ),

        "market_target": tp1_target,
        "market_rr": planned_rr,
        "required_rr": ORB_MIN_RR,

        "obstacle": (
            obstacle
            if obstacle is not None
            else tp1_target
        ),

        "obstacle_type": obstacle_type,

        "target_type": "PARTIAL TP1 NET 2R",

        "pdh": pdh,
        "pdl": pdl,

        "fixed_target": minimum_target,
        "minimum_target": minimum_target,

        "reference_target": reference_target,
        "reference_rr": reference_rr,

        "market_obstacle_found": (
            obstacle is not None
        ),

        "market_filter_mode": "ADVISORY",

        "market_warnings": warnings,

        "atr": atr,
        "atr_buffer": buffer,

        "unit_risk": risk_per_unit(
            entry, stop
        ),

        "unit_profit": profit_per_unit(
            entry, tp1_target
        )
    }


# =========================
# ORIGINAL A/B/C MARKET SPACE
# =========================

def evaluate_market_space(signal, candles):

    if signal["strategy"] == "D":

        return evaluate_orb_space(
            signal,
            candles
        )

    entry = float(signal["entry"])
    stop = float(signal["stop"])

    direction = signal["direction"]
    required_rr = MIN_RR

    if direction not in ("LONG", "SHORT"):
        raise ValueError("Invalid direction")

    if not all(
        math.isfinite(v) and v > 0
        for v in (entry, stop)
    ):
        raise ValueError("Invalid prices")

    if direction == "LONG" and stop >= entry:
        raise ValueError("Invalid LONG stop")

    if direction == "SHORT" and stop <= entry:
        raise ValueError("Invalid SHORT stop")

    if len(candles) < 30:

        return {
            "approved": False,
            "reason": "INSUFFICIENT MARKET DATA"
        }

    atr = calculate_atr(candles)
    buffer = atr * ATR_BUFFER

    levels = find_structure_levels(candles)

    if direction == "LONG":

        obstacles = [
            level
            for level in levels["resistance"]
            if level > entry
        ]

        if not obstacles:

            return {
                "approved": False,
                "reason": "NO CONFIRMED RESISTANCE",
                "atr": atr
            }

        obstacle = min(obstacles)
        target = obstacle - buffer

        if target <= entry:

            return {
                "approved": False,
                "reason": "RESISTANCE TOO CLOSE"
            }

    else:

        obstacles = [
            level
            for level in levels["support"]
            if level < entry
        ]

        if not obstacles:

            return {
                "approved": False,
                "reason": "NO CONFIRMED SUPPORT",
                "atr": atr
            }

        obstacle = max(obstacles)
        target = obstacle + buffer

        if not 0 < target < entry:

            return {
                "approved": False,
                "reason": "SUPPORT TOO CLOSE"
            }

    unit_risk = risk_per_unit(entry, stop)
    unit_profit = profit_per_unit(entry, target)

    if unit_profit <= 0:

        return {
            "approved": False,
            "reason": "NO NET PROFIT SPACE"
        }

    market_rr = calculate_rr(
        entry,
        stop,
        target,
        direction
    )

    approved = market_rr + 1e-9 >= required_rr

    return {
        "approved": approved,

        "reason": (
            "MARKET SPACE APPROVED"
            if approved
            else "INSUFFICIENT MARKET RR"
        ),

        "market_target": target,
        "market_rr": market_rr,
        "required_rr": required_rr,
        "obstacle": obstacle,
        "atr": atr,
        "atr_buffer": buffer,
        "unit_risk": unit_risk,
        "unit_profit": unit_profit
    }


# =========================
# SIGNAL FILTER
# =========================

def apply_market_filter(signal, candles):

    if signal is None:
        return None

    result = evaluate_market_space(
        signal,
        candles
    )

    print("===== MARKET SPACE ANALYSIS =====")
    print("SYMBOL:", signal["symbol"])
    print("STRATEGY:", signal["strategy"])
    print("DIRECTION:", signal["direction"])

    for key, value in result.items():
        print(key.upper(), ":", value)

    if not result["approved"]:

        print("DECISION: MARKET SPACE REJECTED")

        return None

    updated = dict(signal)

    updated["market_target"] = result["market_target"]
    updated["market_rr"] = result["market_rr"]
    updated["market_obstacle"] = result["obstacle"]
    updated["market_atr"] = result["atr"]

    if signal["strategy"] == "D":

        updated["target_type"] = result["target_type"]
        updated["obstacle_type"] = result["obstacle_type"]

        updated["orb_selected_target"] = (
            result["market_target"]
        )

        updated["orb_selected_rr"] = (
            result["market_rr"]
        )

        updated["orb_minimum_target"] = (
            result["minimum_target"]
        )

        updated["market_reference_target"] = (
            result["reference_target"]
        )

        updated["market_reference_rr"] = (
            result["reference_rr"]
        )

        updated["market_obstacle_found"] = (
            result["market_obstacle_found"]
        )

        updated["market_filter_mode"] = (
            result["market_filter_mode"]
        )

        updated["market_warnings"] = (
            result["market_warnings"]
        )

        print(
            "DECISION: ORB ADVISORY APPROVED"
        )

    else:

        print(
            "DECISION: MARKET SPACE APPROVED"
        )

    return updated
