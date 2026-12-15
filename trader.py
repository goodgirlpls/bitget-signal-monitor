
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
