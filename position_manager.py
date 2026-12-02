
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
# POSITION MANAGER V3.5
# =========================

POSITION_MANAGER_VERSION = "3.5"


# =========================
# A/B FIXED REWARD SETTINGS
# =========================

AB_FIXED_RR = 3.0
AB_RESEARCH_RR = (3.0, 5.0)

AB_TP_RATIO = 1.0

AB_MANAGEMENT_MODE = "AB_FIXED"


# =========================
# LEGACY / C SETTINGS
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

        raise ValueError(
            "Invalid positive value"
        )

    return value


def validate_position(
    entry,
    initial_stop,
    direction
):

    entry = positive(entry)

    initial_stop = positive(initial_stop)

    if direction == "LONG":

        if initial_stop >= entry:

            raise ValueError(
                "Invalid LONG stop"
            )

    elif direction == "SHORT":

        if initial_stop <= entry:

            raise ValueError(
                "Invalid SHORT stop"
            )

    else:

        raise ValueError(
            "Invalid direction"
        )

    return entry, initial_stop


# =========================
# COST ADJUSTED BREAKEVEN
# =========================

def calculate_breakeven(
    entry,
    direction
):

    entry = positive(entry)

    entry_cost = (
        ENTRY_FEE + SLIPPAGE
    )

    exit_cost = (
        EXIT_FEE + SLIPPAGE
    )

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

    raise ValueError(
        "Invalid direction"
    )


# =========================
# FIXED REWARD TARGETS
# A / B RESEARCH
# =========================

def calculate_fixed_targets(
    entry,
    initial_stop,
    direction,
    required_rr=AB_FIXED_RR
):

    entry, initial_stop = (
        validate_position(
            entry,
            initial_stop,
            direction
        )
    )

    required_rr = positive(
        required_rr
    )

    if required_rr not in AB_RESEARCH_RR:

        raise ValueError(
            "Unsupported AB fixed RR"
        )

    initial_risk = risk_per_unit(
        entry,
        initial_stop
    )

    target = calculate_target(
        entry,
        initial_stop,
        direction,
        required_rr
    )

    target = positive(target)

    if direction == "LONG":

        if target <= entry:

            raise ValueError(
                "Invalid LONG fixed target"
            )

    else:

        if target >= entry:

            raise ValueError(
                "Invalid SHORT fixed target"
            )

    actual_rr = calculate_current_r(
        entry,
        initial_stop,
        target,
        direction
    )

    if not math.isclose(
        actual_rr,
        required_rr,
        rel_tol=1e-9,
        abs_tol=1e-9
    ):

        raise RuntimeError(
            "Fixed target RR mismatch"
        )

    return {
        "initial_risk": initial_risk,

        "target": target,
        "required_rr": required_rr,

        "tp1": target,
        "tp1_ratio": AB_TP_RATIO,
        "tp1_r": required_rr,

        "breakeven": None,
        "breakeven_trigger": None,
        "breakeven_r": None,

        "trail_start": None,
        "trail_start_r": None,

        "management_mode": AB_MANAGEMENT_MODE,

        "full_take_profit": True,
        "partial_take_profit": False,

        "breakeven_enabled": False,
        "trailing_enabled": False
    }


# =========================
# AB RESEARCH COMPARISON
# =========================

def compare_fixed_targets(
    entry,
    initial_stop,
    direction
):

    results = {}

    for required_rr in AB_RESEARCH_RR:

        label = f"{required_rr:g}R"

        try:

            results[label] = (
                calculate_fixed_targets(
                    entry=entry,
                    initial_stop=initial_stop,
                    direction=direction,
                    required_rr=required_rr
                )
            )

        except (
            ValueError,
            RuntimeError,
            TypeError,
            OverflowError
        ) as error:

            results[label] = {
                "available": False,
                "reason": str(error)
            }

    return results


# =========================
# POSITION TARGETS
# LEGACY / C / D
# =========================

def calculate_position_targets(
    entry,
    initial_stop,
    direction,
    strategy=None,
    management_mode=None,
    fixed_rr=AB_FIXED_RR
):

    entry, initial_stop = (
        validate_position(
            entry,
            initial_stop,
            direction
        )
    )

    # New fixed reward mode must
    # be selected explicitly.
    #
    # Existing trader.py calls remain
    # compatible with legacy positions.

    if management_mode == AB_MANAGEMENT_MODE:

        if strategy not in ("A", "B"):

            raise ValueError(
                "AB fixed mode requires A or B"
            )

        return calculate_fixed_targets(
            entry=entry,
            initial_stop=initial_stop,
            direction=direction,
            required_rr=fixed_rr
        )

    if management_mode not in (
        None,
        "ABC_DYNAMIC",
        "ORB_DYNAMIC"
    ):

        raise ValueError(
            "Unsupported management mode"
        )

    initial_risk = risk_per_unit(
        entry,
        initial_stop
    )

    is_orb = strategy == "D"

    if (
        management_mode == "ORB_DYNAMIC"
        and not is_orb
    ):

        raise ValueError(
            "ORB mode requires strategy D"
        )

    if (
        management_mode == "ABC_DYNAMIC"
        and is_orb
    ):

        raise ValueError(
            "Invalid dynamic management mode"
        )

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
        ),

        "full_take_profit": False,
        "partial_take_profit": True,

        "breakeven_enabled": True,
        "trailing_enabled": True
    }


# =========================
# PRICE TRIGGER CHECK
# =========================

def price_reached(
    direction,
    market_price,
    trigger_price
):

    market_price = positive(
        market_price
    )

    trigger_price = positive(
        trigger_price
    )

    if direction == "LONG":

        return (
            market_price >= trigger_price
        )

    if direction == "SHORT":

        return (
            market_price <= trigger_price
        )

    raise ValueError(
        "Invalid direction"
    )


# =========================
# CURRENT NET R MULTIPLE
# =========================

def calculate_current_r(
    entry,
    initial_stop,
    market_price,
    direction
):

    entry, initial_stop = (
        validate_position(
            entry,
            initial_stop,
            direction
        )
    )

    market_price = positive(
        market_price
    )

    if direction == "LONG":

        gross_profit = (
            market_price - entry
        )

    else:

        gross_profit = (
            entry - market_price
        )

    initial_risk = risk_per_unit(
        entry,
        initial_stop
    )

    estimated_cost = (
        entry * (
            ENTRY_FEE + SLIPPAGE
        )
        + market_price * (
            EXIT_FEE + SLIPPAGE
        )
    )

    net_profit = (
        gross_profit - estimated_cost
    )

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

    current_stop = positive(
        current_stop
    )

    candidate_stop = positive(
        candidate_stop
    )

    market_price = positive(
        market_price
    )

    if direction == "LONG":

        if (
            current_stop
            < candidate_stop
            < market_price
        ):

            return candidate_stop

    elif direction == "SHORT":

        if (
            market_price
            < candidate_stop
            < current_stop
        ):

            return candidate_stop

    else:

        raise ValueError(
            "Invalid direction"
        )

    return current_stop


# =========================
# TRAILING STOP
# LEGACY / C / D
# =========================

def calculate_trailing_stop(
    direction,
    current_stop,
    structure_level,
    atr,
    market_price
):

    current_stop = positive(
        current_stop
    )

    structure_level = positive(
        structure_level
    )

    atr = positive(atr)

    market_price = positive(
        market_price
    )

    buffer = (
        atr * TRAIL_ATR_BUFFER
    )

    if direction == "LONG":

        candidate = (
            structure_level - buffer
        )

    elif direction == "SHORT":

        candidate = (
            structure_level + buffer
        )

    else:

        raise ValueError(
            "Invalid direction"
        )

    if candidate <= 0:

        return current_stop

    return improve_stop(
        direction=direction,
        current_stop=current_stop,
        candidate_stop=candidate,
        market_price=market_price
    )


# =========================
# TEST HELPERS
# =========================

def assert_raises(
    exception_type,
    function,
    *args,
    **kwargs
):

    try:

        function(
            *args,
            **kwargs
        )

    except exception_type:

        return

    raise AssertionError(
        "Expected exception was not raised"
    )


# =========================
# SELF TEST
# NO API / NO ORDERS
# =========================

def self_test():

    print(
        "===== POSITION MANAGER V3.5 TEST ====="
    )

    # =====================
    # ORIGINAL ORB TESTS
    # =====================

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

        assert (
            targets["management_mode"]
            == "ORB_DYNAMIC"
        )

        for key, expected_r in [
            (
                "breakeven_trigger",
                ORB_BREAKEVEN_R
            ),
            (
                "tp1",
                ORB_TP1_R
            ),
            (
                "trail_start",
                ORB_TRAIL_START_R
            )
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

        assert (
            targets["tp1_ratio"]
            == ORB_TP1_RATIO
        )

        print(
            direction,
            "ORB TARGETS PASSED"
        )

    # =====================
    # A/B FIXED TARGET TESTS
    # =====================

    for strategy in ("A", "B"):

        for direction, entry, stop in [
            ("LONG", 100, 99),
            ("SHORT", 100, 101)
        ]:

            for required_rr in AB_RESEARCH_RR:

                targets = calculate_position_targets(
                    entry=entry,
                    initial_stop=stop,
                    direction=direction,
                    strategy=strategy,
                    management_mode=AB_MANAGEMENT_MODE,
                    fixed_rr=required_rr
                )

                actual_rr = calculate_current_r(
                    entry,
                    stop,
                    targets["target"],
                    direction
                )

                assert math.isclose(
                    actual_rr,
                    required_rr,
                    rel_tol=1e-9,
                    abs_tol=1e-9
                )

                assert (
                    targets["management_mode"]
                    == AB_MANAGEMENT_MODE
                )

                assert (
                    targets["tp1_ratio"]
                    == 1.0
                )

                assert (
                    targets["full_take_profit"]
                    is True
                )

                assert (
                    targets["partial_take_profit"]
                    is False
                )

                assert (
                    targets["breakeven_enabled"]
                    is False
                )

                assert (
                    targets["trailing_enabled"]
                    is False
                )

                assert (
                    targets["breakeven_trigger"]
                    is None
                )

                assert (
                    targets["trail_start"]
                    is None
                )

                if direction == "LONG":

                    assert (
                        stop
                        < entry
                        < targets["target"]
                    )

                else:

                    assert (
                        targets["target"]
                        < entry
                        < stop
                    )

                print(
                    strategy,
                    direction,
                    f"{required_rr:g}R",
                    "FIXED TARGET PASSED"
                )

    # =====================
    # RESEARCH COMPARISON
    # =====================

    comparison = compare_fixed_targets(
        100,
        99,
        "LONG"
    )

    assert "3R" in comparison
    assert "5R" in comparison

    assert (
        comparison["5R"]["target"]
        > comparison["3R"]["target"]
    )

    comparison = compare_fixed_targets(
        100,
        101,
        "SHORT"
    )

    assert (
        comparison["5R"]["target"]
        < comparison["3R"]["target"]
    )

    print(
        "3R / 5R COMPARISON PASSED"
    )

    # =====================
    # LEGACY COMPATIBILITY
    # =====================

    for strategy in (
        None,
        "A",
        "B",
        "C"
    ):

        targets = calculate_position_targets(
            100,
            99,
            "LONG",
            strategy=strategy
        )

        assert (
            targets["tp1_ratio"]
            == TP1_RATIO
        )

        assert (
            targets["tp1_r"]
            == TP1_R
        )

        assert (
            targets["trail_start_r"]
            == TRAIL_START_R
        )

        assert (
            targets["management_mode"]
            == "ABC_DYNAMIC"
        )

    print(
        "LEGACY COMPATIBILITY PASSED"
    )

    # =====================
    # STOP IMPROVEMENT TESTS
    # =====================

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

    print(
        "STOP IMPROVEMENT PASSED"
    )

    # =====================
    # INVALID INPUT TESTS
    # =====================

    assert_raises(
        ValueError,
        calculate_fixed_targets,
        100,
        101,
        "LONG"
    )

    assert_raises(
        ValueError,
        calculate_fixed_targets,
        100,
        99,
        "SHORT"
    )

    assert_raises(
        ValueError,
        calculate_fixed_targets,
        100,
        99,
        "LONG",
        required_rr=2.0
    )

    assert_raises(
        ValueError,
        calculate_position_targets,
        100,
        99,
        "LONG",
        strategy="D",
        management_mode=AB_MANAGEMENT_MODE
    )

    assert_raises(
        ValueError,
        calculate_fixed_targets,
        float("nan"),
        99,
        "LONG"
    )

    assert_raises(
        ValueError,
        calculate_fixed_targets,
        100,
        100,
        "LONG"
    )

    print(
        "INVALID INPUT TESTS PASSED"
    )

    print(
        "ALL POSITION MANAGEMENT TESTS PASSED"
    )

    print(
        "NO API REQUESTS OR ORDERS WERE PLACED"
    )


if __name__ == "__main__":

    self_test()
