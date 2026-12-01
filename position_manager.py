
import math

from risk import (
    ENTRY_FEE,
    EXIT_FEE,
    SLIPPAGE,
    ORB_BREAKEVEN_R,
    ORB_TP1_R,
    ORB_TP1_RATIO,
    ORB_TRAIL_START_R,
    risk_per_unit,
    calculate_target
)


# =========================
# A/B/C POSITION SETTINGS
# =========================

TP1_R = 2.0
TP1_RATIO = 0.5
TRAIL_START_R = 3.0
TRAIL_ATR_BUFFER = 0.15


# =========================
# VALIDATION
# =========================

def positive(value):

    value = float(value)

    if not math.isfinite(value) or value <= 0:
        raise ValueError("Invalid positive value")

    return value


# =========================
# COST ADJUSTED BREAKEVEN
# =========================

def calculate_breakeven(entry, direction):

    entry = positive(entry)

    entry_cost = ENTRY_FEE + SLIPPAGE
    exit_cost = EXIT_FEE + SLIPPAGE

    if direction == "LONG":

        return (
            entry * (1 + entry_cost)
            / (1 - exit_cost)
        )

    if direction == "SHORT":

        return (
            entry * (1 - entry_cost)
            / (1 + exit_cost)
        )

    raise ValueError("Invalid direction")


# =========================
# POSITION TARGETS V3.3
# =========================

def calculate_position_targets(
    entry,
    initial_stop,
    direction,
    strategy=None
):

    entry = positive(entry)
    initial_stop = positive(initial_stop)

    if direction == "LONG":

        if initial_stop >= entry:
            raise ValueError("Invalid LONG stop")

    elif direction == "SHORT":

        if initial_stop <= entry:
            raise ValueError("Invalid SHORT stop")

    else:

        raise ValueError("Invalid direction")

    initial_risk = risk_per_unit(
        entry,
        initial_stop
    )

    is_orb = strategy == "D"

    if is_orb:

        tp1_r = ORB_TP1_R
        tp1_ratio = ORB_TP1_RATIO
        breakeven_r = ORB_BREAKEVEN_R
        trail_start_r = ORB_TRAIL_START_R

    else:

        tp1_r = TP1_R
        tp1_ratio = TP1_RATIO
        breakeven_r = TP1_R
        trail_start_r = TRAIL_START_R

    tp1 = calculate_target(
        entry,
        initial_stop,
        direction,
        tp1_r
    )

    breakeven_trigger = calculate_target(
        entry,
        initial_stop,
        direction,
        breakeven_r
    )

    trail_start = calculate_target(
        entry,
        initial_stop,
        direction,
        trail_start_r
    )

    breakeven = calculate_breakeven(
        entry,
        direction
    )

    return {
        "initial_risk": initial_risk,

        "tp1": tp1,
        "tp1_ratio": tp1_ratio,
        "tp1_r": tp1_r,

        "breakeven": breakeven,
        "breakeven_trigger": breakeven_trigger,
        "breakeven_r": breakeven_r,

        "trail_start": trail_start,
        "trail_start_r": trail_start_r,

        "management_mode": (
            "ORB_DYNAMIC"
            if is_orb
            else "ABC_DYNAMIC"
        )
    }


# =========================
# PRICE TRIGGER CHECK
# =========================

def price_reached(
    direction,
    market_price,
    trigger_price
):

    market_price = positive(market_price)
    trigger_price = positive(trigger_price)

    if direction == "LONG":

        return market_price >= trigger_price

    if direction == "SHORT":

        return market_price <= trigger_price

    raise ValueError("Invalid direction")


# =========================
# CURRENT NET R MULTIPLE
# =========================

def calculate_current_r(
    entry,
    initial_stop,
    market_price,
    direction
):

    entry = positive(entry)
    initial_stop = positive(initial_stop)
    market_price = positive(market_price)

    if direction == "LONG":

        if initial_stop >= entry:
            raise ValueError("Invalid LONG stop")

        gross_profit = market_price - entry

    elif direction == "SHORT":

        if initial_stop <= entry:
            raise ValueError("Invalid SHORT stop")

        gross_profit = entry - market_price

    else:

        raise ValueError("Invalid direction")

    initial_risk = risk_per_unit(
        entry,
        initial_stop
    )

    estimated_cost = (
        entry * (ENTRY_FEE + SLIPPAGE)
        + market_price * (EXIT_FEE + SLIPPAGE)
    )

    net_profit = gross_profit - estimated_cost

    return net_profit / initial_risk


# =========================
# PROTECTIVE STOP CHECK
# =========================

def improve_stop(
    direction,
    current_stop,
    candidate_stop,
    market_price
):

    current_stop = positive(current_stop)
    candidate_stop = positive(candidate_stop)
    market_price = positive(market_price)

    if direction == "LONG":

        if current_stop < candidate_stop < market_price:

            return candidate_stop

    elif direction == "SHORT":

        if market_price < candidate_stop < current_stop:

            return candidate_stop

    else:

        raise ValueError("Invalid direction")

    return current_stop


# =========================
# TRAILING STOP
# =========================

def calculate_trailing_stop(
    direction,
    current_stop,
    structure_level,
    atr,
    market_price
):

    current_stop = positive(current_stop)
    structure_level = positive(structure_level)
    atr = positive(atr)
    market_price = positive(market_price)

    buffer = atr * TRAIL_ATR_BUFFER

    if direction == "LONG":

        candidate = structure_level - buffer

    elif direction == "SHORT":

        candidate = structure_level + buffer

    else:

        raise ValueError("Invalid direction")

    if candidate <= 0:

        return current_stop

    return improve_stop(
        direction=direction,
        current_stop=current_stop,
        candidate_stop=candidate,
        market_price=market_price
    )


# =========================
# SELF TEST
# =========================

def self_test():

    for direction, entry, stop in [
        ("LONG", 100, 99),
        ("SHORT", 100, 101)
    ]:

        targets = calculate_position_targets(
            entry,
            stop,
            direction,
            strategy="D"
        )

        for key, expected_r in [
            ("breakeven_trigger", ORB_BREAKEVEN_R),
            ("tp1", ORB_TP1_R),
            ("trail_start", ORB_TRAIL_START_R)
        ]:

            actual_r = calculate_current_r(
                entry,
                stop,
                targets[key],
                direction
            )

            assert math.isclose(
                actual_r,
                expected_r,
                rel_tol=1e-9,
                abs_tol=1e-9
            )

        assert math.isclose(
            calculate_current_r(
                entry,
                stop,
                targets["breakeven"],
                direction
            ),
            0.0,
            abs_tol=1e-9
        )

        assert price_reached(
            direction,
            targets["tp1"],
            targets["tp1"]
        )

        print(direction, "ORB TARGETS PASSED")

    assert improve_stop(
        "LONG", 99, 101, 105
    ) == 101

    assert improve_stop(
        "LONG", 101, 99, 105
    ) == 101

    assert improve_stop(
        "SHORT", 101, 99, 95
    ) == 99

    assert improve_stop(
        "SHORT", 99, 101, 95
    ) == 99

    abc = calculate_position_targets(
        100,
        99,
        "LONG"
    )

    assert abc["tp1_ratio"] == TP1_RATIO
    assert abc["tp1_r"] == TP1_R
    assert abc["trail_start_r"] == TRAIL_START_R

    print("ALL POSITION MANAGEMENT TESTS PASSED")


if __name__ == "__main__":

    self_test()
