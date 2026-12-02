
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
# MARKET SPACE V3.5
# =========================

MARKET_SPACE_VERSION = "3.5"

LOOKBACK = 120

PIVOT_LEFT = 3
PIVOT_RIGHT = 3

ATR_PERIOD = 14
ATR_BUFFER = 0.15

AB_MIN_RR = 3.0
AB_RESEARCH_RR = (3.0, 5.0)

C_MIN_RR = MIN_RR


# =========================
# PRICE VALIDATION
# =========================

def positive_price(value):

    try:

        value = float(value)

    except (
        ValueError,
        TypeError,
        OverflowError
    ):

        return None

    if not math.isfinite(value):

        return None

    if value <= 0:

        return None

    return value


def validate_signal_prices(signal):

    entry = positive_price(
        signal.get("entry")
    )

    stop = positive_price(
        signal.get("stop")
    )

    direction = signal.get(
        "direction"
    )

    if entry is None or stop is None:

        raise ValueError(
            "Invalid signal prices"
        )

    if direction not in (
        "LONG",
        "SHORT"
    ):

        raise ValueError(
            "Invalid direction"
        )

    if (
        direction == "LONG"
        and stop >= entry
    ):

        raise ValueError(
            "Invalid LONG stop"
        )

    if (
        direction == "SHORT"
        and stop <= entry
    ):

        raise ValueError(
            "Invalid SHORT stop"
        )

    return entry, stop, direction


def valid_target(
    entry,
    target,
    direction
):

    target = positive_price(target)

    if target is None:

        return False

    if direction == "LONG":

        return target > entry

    if direction == "SHORT":

        return target < entry

    return False


# =========================
# ATR
# =========================

def calculate_atr(candles):

    if len(candles) < ATR_PERIOD + 1:

        raise ValueError(
            "Insufficient ATR data"
        )

    true_ranges = []

    for i in range(
        1,
        len(candles)
    ):

        current = candles[i]

        previous = candles[i - 1]

        tr = max(
            current["high"]
            - current["low"],

            abs(
                current["high"]
                - previous["close"]
            ),

            abs(
                current["low"]
                - previous["close"]
            )
        )

        true_ranges.append(tr)

    atr = (
        sum(
            true_ranges[-ATR_PERIOD:]
        ) / ATR_PERIOD
    )

    if (
        not math.isfinite(atr)
        or atr <= 0
    ):

        raise ValueError(
            "Invalid ATR"
        )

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

            +

            history[
                i + 1:
                i + PIVOT_RIGHT + 1
            ]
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
        "resistance": sorted(
            set(resistance)
        ),

        "support": sorted(
            set(support)
        )
    }


# =========================
# STRUCTURE REFERENCE
# =========================

def evaluate_structure_reference(
    entry,
    stop,
    direction,
    candles
):

    result = {
        "atr": None,
        "atr_buffer": None,
        "obstacle": None,
        "target": None,
        "rr": None,
        "status": "UNAVAILABLE"
    }

    if len(candles) < 30:

        result["status"] = (
            "INSUFFICIENT MARKET DATA"
        )

        return result

    try:

        atr = calculate_atr(
            candles
        )

        buffer = atr * ATR_BUFFER

        levels = find_structure_levels(
            candles
        )

    except (
        ValueError,
        TypeError,
        KeyError
    ):

        return result

    result["atr"] = atr

    result["atr_buffer"] = buffer

    if direction == "LONG":

        candidates = [
            level
            for level
            in levels["resistance"]
            if level > entry
        ]

        if not candidates:

            result["status"] = (
                "NO CONFIRMED RESISTANCE"
            )

            return result

        obstacle = min(candidates)

        target = obstacle - buffer

    else:

        candidates = [
            level
            for level
            in levels["support"]
            if 0 < level < entry
        ]

        if not candidates:

            result["status"] = (
                "NO CONFIRMED SUPPORT"
            )

            return result

        obstacle = max(candidates)

        target = obstacle + buffer

    result["obstacle"] = obstacle

    if not valid_target(
        entry,
        target,
        direction
    ):

        result["status"] = (
            "OBSTACLE TOO CLOSE"
        )

        return result

    if profit_per_unit(
        entry,
        target
    ) <= 0:

        result["status"] = (
            "NO NET PROFIT SPACE"
        )

        return result

    rr = calculate_rr(
        entry,
        stop,
        target,
        direction
    )

    result["target"] = target

    result["rr"] = rr

    result["status"] = "AVAILABLE"

    return result


# =========================
# A/B FIXED REWARD RESEARCH
# =========================

def evaluate_fixed_targets(
    entry,
    stop,
    direction
):

    targets = {}

    for required_rr in AB_RESEARCH_RR:

        label = f"{required_rr:g}R"

        try:

            target = calculate_target(
                entry,
                stop,
                direction,
                required_rr
            )

            if not valid_target(
                entry,
                target,
                direction
            ):

                targets[label] = None

                continue

            actual_rr = calculate_rr(
                entry,
                stop,
                target,
                direction
            )

            if actual_rr + 1e-9 < required_rr:

                targets[label] = None

                continue

            targets[label] = {
                "target": target,
                "net_rr": actual_rr,
                "unit_profit": profit_per_unit(
                    entry,
                    target
                ),
                "unit_risk": risk_per_unit(
                    entry,
                    stop
                )
            }

        except (
            ValueError,
            TypeError,
            OverflowError
        ):

            targets[label] = None

    return targets


# =========================
# HISTORICAL MA REFERENCE
# =========================

def evaluate_previous_ma_target(
    signal,
    entry,
    stop,
    direction
):

    # The historical compression target
    # is calculated by monitor.py.
    #
    # It already contains an ATR buffer.
    # Do not apply a second buffer.

    target = positive_price(
        signal.get(
            "previous_ma_target"
        )
    )

    result = {
        "target": None,
        "rr": None,
        "status": "UNAVAILABLE"
    }

    if target is None:

        return result

    if not valid_target(
        entry,
        target,
        direction
    ):

        result["status"] = (
            "INVALID MA TARGET"
        )

        return result

    if profit_per_unit(
        entry,
        target
    ) <= 0:

        result["status"] = (
            "NO NET PROFIT SPACE"
        )

        return result

    rr = calculate_rr(
        entry,
        stop,
        target,
        direction
    )

    result["target"] = target

    result["rr"] = rr

    result["status"] = "AVAILABLE"

    return result


# =========================
# A/B MARKET SPACE RESEARCH
# =========================

def evaluate_dual_ma_space(
    signal,
    candles
):

    entry, stop, direction = (
        validate_signal_prices(signal)
    )

    fixed_targets = evaluate_fixed_targets(
        entry,
        stop,
        direction
    )

    structure = evaluate_structure_reference(
        entry,
        stop,
        direction,
        candles
    )

    ma_reference = evaluate_previous_ma_target(
        signal,
        entry,
        stop,
        direction
    )

    warnings = []

    primary = fixed_targets.get(
        "3R"
    )

    secondary = fixed_targets.get(
        "5R"
    )

    if primary is None:

        return {
            "approved": False,
            "reason": "INVALID FIXED 3R TARGET",
            "market_filter_mode": "RESEARCH",
            "research_only": True
        }

    if secondary is None:

        warnings.append(
            "FIXED 5R TARGET UNAVAILABLE"
        )

    structure_rr = structure["rr"]

    structure_target = structure["target"]

    ma_rr = ma_reference["rr"]

    ma_target = ma_reference["target"]

    if structure_rr is None:

        warnings.append(
            "STRUCTURE REFERENCE UNAVAILABLE"
        )

    elif structure_rr + 1e-9 < AB_MIN_RR:

        warnings.append(
            "STRUCTURE SPACE BELOW 3R"
        )

    if ma_rr is None:

        warnings.append(
            "HISTORICAL MA REFERENCE UNAVAILABLE"
        )

    elif ma_rr + 1e-9 < AB_MIN_RR:

        warnings.append(
            "HISTORICAL MA SPACE BELOW 3R"
        )

    atr = structure["atr"]

    if atr is None:

        atr = positive_price(
            signal.get("market_atr")
        )

    stop_distance = abs(
        entry - stop
    )

    if atr is not None:

        if stop_distance < atr:

            warnings.append(
                "STOP DISTANCE BELOW 1 ATR"
            )

    if signal.get(
        "execution_warning"
    ):

        warnings.append(
            signal["execution_warning"]
        )

    # Compare theoretical targets
    # with known market obstacles.
    #
    # These are observations only,
    # not proof of achievable reward.

    references = []

    if structure_target is not None:

        references.append((
            structure_target,
            "STRUCTURE"
        ))

    if ma_target is not None:

        references.append((
            ma_target,
            "HISTORICAL MA"
        ))

    nearest_target = None

    nearest_type = "NONE"

    if references:

        if direction == "LONG":

            nearest_target, nearest_type = min(
                references,
                key=lambda item: item[0]
            )

        else:

            nearest_target, nearest_type = max(
                references,
                key=lambda item: item[0]
            )

    nearest_rr = None

    if nearest_target is not None:

        nearest_rr = calculate_rr(
            entry,
            stop,
            nearest_target,
            direction
        )

    target_3r = primary["target"]

    target_5r = (
        secondary["target"]
        if secondary is not None
        else None
    )

    if nearest_rr is not None:

        if nearest_rr + 1e-9 < 3.0:

            warnings.append(
                "3R TARGET BEYOND NEAREST REFERENCE"
            )

        if (
            target_5r is not None
            and nearest_rr + 1e-9 < 5.0
        ):

            warnings.append(
                "5R TARGET BEYOND NEAREST REFERENCE"
            )

    return {
        "approved": True,

        "reason": (
            "DUAL MA RESEARCH PLAN VALID"
        ),

        "research_only": True,

        "execution_allowed": False,

        "market_filter_mode": "RESEARCH",

        "required_rr": AB_MIN_RR,

        "fixed_target_3r": target_3r,

        "fixed_rr_3r": primary["net_rr"],

        "fixed_target_5r": target_5r,

        "fixed_rr_5r": (
            secondary["net_rr"]
            if secondary is not None
            else None
        ),

        "ma_reference_target": ma_target,

        "ma_reference_rr": ma_rr,

        "ma_reference_status": (
            ma_reference["status"]
        ),

        "structure_reference_target": (
            structure_target
        ),

        "structure_reference_rr": (
            structure_rr
        ),

        "structure_reference_status": (
            structure["status"]
        ),

        "nearest_reference_target": (
            nearest_target
        ),

        "nearest_reference_rr": (
            nearest_rr
        ),

        "nearest_reference_type": (
            nearest_type
        ),

        "atr": atr,

        "stop_distance": stop_distance,

        "unit_risk": risk_per_unit(
            entry,
            stop
        ),

        "market_warnings": warnings
    }


# =========================
# ORB V3.3 MARKET SPACE
# ORIGINAL ADVISORY LOGIC
# =========================

def evaluate_orb_space(
    signal,
    candles
):

    entry = float(signal["entry"])

    stop = float(signal["stop"])

    direction = signal["direction"]

    if direction not in (
        "LONG",
        "SHORT"
    ):

        raise ValueError(
            "Invalid ORB direction"
        )

    if not all(
        math.isfinite(v) and v > 0
        for v in (entry, stop)
    ):

        raise ValueError(
            "Invalid ORB prices"
        )

    if (
        direction == "LONG"
        and stop >= entry
    ):

        raise ValueError(
            "Invalid LONG stop"
        )

    if (
        direction == "SHORT"
        and stop <= entry
    ):

        raise ValueError(
            "Invalid SHORT stop"
        )

    minimum_target = calculate_target(
        entry,
        stop,
        direction,
        ORB_MIN_RR
    )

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

            atr = calculate_atr(
                candles
            )

            buffer = atr * ATR_BUFFER

            levels = find_structure_levels(
                candles
            )

        except (
            ValueError,
            KeyError,
            TypeError
        ):

            warnings.append(
                "MARKET STRUCTURE UNAVAILABLE"
            )

    else:

        warnings.append(
            "INSUFFICIENT MARKET DATA"
        )

    pdh = None

    pdl = None

    try:

        raw_pdh = float(
            signal.get("pdh")
        )

        raw_pdl = float(
            signal.get("pdl")
        )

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

    except (
        ValueError,
        TypeError
    ):

        warnings.append(
            "PDH OR PDL UNAVAILABLE"
        )

    obstacle = None

    obstacle_type = "NONE"

    reference_target = None

    reference_rr = None

    if direction == "LONG":

        obstacles = [
            (
                level,
                "RESISTANCE"
            )
            for level
            in levels["resistance"]
            if level > entry
        ]

        if (
            pdh is not None
            and pdh > entry
        ):

            obstacles.append((
                pdh,
                "PDH"
            ))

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
            (
                level,
                "SUPPORT"
            )
            for level
            in levels["support"]
            if 0 < level < entry
        ]

        if (
            pdl is not None
            and pdl < entry
        ):

            obstacles.append((
                pdl,
                "PDL"
            ))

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
            entry,
            stop
        ),

        "unit_profit": profit_per_unit(
            entry,
            tp1_target
        )
    }


# =========================
# ORIGINAL STRUCTURE FILTER
# LEGACY ABC / CONTROL C
# =========================

def evaluate_legacy_market_space(
    signal,
    candles
):

    entry, stop, direction = (
        validate_signal_prices(signal)
    )

    required_rr = MIN_RR

    if len(candles) < 30:

        return {
            "approved": False,
            "reason": "INSUFFICIENT MARKET DATA"
        }

    atr = calculate_atr(
        candles
    )

    buffer = atr * ATR_BUFFER

    levels = find_structure_levels(
        candles
    )

    if direction == "LONG":

        obstacles = [
            level
            for level
            in levels["resistance"]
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
            for level
            in levels["support"]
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

    unit_risk = risk_per_unit(
        entry,
        stop
    )

    unit_profit = profit_per_unit(
        entry,
        target
    )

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

    approved = (
        market_rr + 1e-9 >= required_rr
    )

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
# MARKET SPACE DISPATCH
# =========================

def evaluate_market_space(
    signal,
    candles
):

    strategy = signal["strategy"]

    if strategy == "D":

        return evaluate_orb_space(
            signal,
            candles
        )

    if strategy in ("A", "B"):

        if signal.get(
            "research_only"
        ) is True:

            return evaluate_dual_ma_space(
                signal,
                candles
            )

        # Fail closed for experimental
        # A/B signals attempting execution.

        if str(
            signal.get("version", "")
        ) == "3.5":

            return {
                "approved": False,
                "reason": (
                    "V3.5 AB EXECUTION NOT ENABLED"
                )
            }

        return evaluate_legacy_market_space(
            signal,
            candles
        )

    if strategy == "C":

        return evaluate_legacy_market_space(
            signal,
            candles
        )

    return {
        "approved": False,
        "reason": "UNKNOWN STRATEGY"
    }


# =========================
# ANALYSIS LOG
# =========================

def print_market_analysis(
    signal,
    result,
    title
):

    print(
        f"===== {title} ====="
    )

    print(
        "MARKET SPACE VERSION:",
        MARKET_SPACE_VERSION
    )

    print(
        "SYMBOL:",
        signal["symbol"]
    )

    print(
        "STRATEGY:",
        signal["strategy"]
    )

    print(
        "DIRECTION:",
        signal["direction"]
    )

    for key, value in result.items():

        print(
            key.upper(),
            ":",
            value
        )


# =========================
# SIGNAL FILTER
# =========================

def apply_market_filter(
    signal,
    candles
):

    if signal is None:

        return None

    strategy = signal["strategy"]

    result = evaluate_market_space(
        signal,
        candles
    )

    # =====================
    # A/B RESEARCH MODE
    # =====================

    if (
        strategy in ("A", "B")
        and signal.get(
            "research_only"
        ) is True
    ):

        print_market_analysis(
            signal,
            result,
            "DUAL MA V3.5 RESEARCH"
        )

        if not result["approved"]:

            print(
                "DECISION: INVALID AB RESEARCH PLAN"
            )

            return None

        # monitor.py V3.5 expects this
        # function to return the legacy
        # filter result for comparison.
        #
        # A legacy rejection does not
        # delete the original research
        # signal in monitor.py.

        try:

            legacy = (
                evaluate_legacy_market_space(
                    signal,
                    candles
                )
            )

        except (
            ValueError,
            TypeError,
            KeyError,
            OverflowError
        ) as error:

            print(
                "LEGACY COMPARISON FAILED:",
                str(error)
            )

            return None

        print_market_analysis(
            signal,
            legacy,
            "LEGACY STRUCTURE COMPARISON"
        )

        if not legacy["approved"]:

            print(
                "LEGACY FILTER: REJECTED"
            )

            print(
                "AB RESEARCH SIGNAL RETAINED "
                "BY MONITOR"
            )

            return None

        updated = dict(signal)

        updated["research_only"] = True

        updated["execution_allowed"] = False

        updated["market_filter_mode"] = (
            "RESEARCH"
        )

        updated["market_target"] = (
            legacy["market_target"]
        )

        updated["market_rr"] = (
            legacy["market_rr"]
        )

        updated["market_obstacle"] = (
            legacy["obstacle"]
        )

        updated["market_atr"] = (
            legacy["atr"]
        )

        updated["ab_market_research"] = (
            result
        )

        print(
            "DECISION: AB RESEARCH COMPARISON PASSED"
        )

        return updated

    # =====================
    # ORIGINAL FILTER
    # =====================

    print_market_analysis(
        signal,
        result,
        "MARKET SPACE ANALYSIS"
    )

    if not result["approved"]:

        print(
            "DECISION: MARKET SPACE REJECTED"
        )

        return None

    updated = dict(signal)

    updated["market_target"] = (
        result["market_target"]
    )

    updated["market_rr"] = (
        result["market_rr"]
    )

    updated["market_obstacle"] = (
        result["obstacle"]
    )

    updated["market_atr"] = (
        result["atr"]
    )

    # =====================
    # ORB COMPATIBILITY
    # =====================

    if strategy == "D":

        updated["target_type"] = (
            result["target_type"]
        )

        updated["obstacle_type"] = (
            result["obstacle_type"]
        )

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
