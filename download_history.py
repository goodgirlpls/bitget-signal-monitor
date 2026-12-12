
import argparse
import csv
import json
import math
import time
import urllib.request
import urllib.parse

from pathlib import Path
from datetime import datetime, timezone


# =========================
# HISTORY CONFIGURATION
# =========================

BASE_URL = "https://api.bitget.com"

ENDPOINT = "/api/v2/mix/market/history-candles"

PRODUCT_TYPE = "USDT-FUTURES"

SYMBOLS = (
    "BTCUSDT",
    "ETHUSDT",
    "SOLUSDT"
)

INTERVALS = {
    "1m": 60000,
    "5m": 300000
}

PAGE_LIMIT = 200

REQUEST_DELAY = 0.15

MAX_RETRIES = 6

WARMUP_DAYS = 5

DATA_DIR = Path("data")

FIELDS = [
    "time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "quote_volume"
]


# =========================
# TIME UTILITIES
# =========================

def utc_text(timestamp):

    return datetime.fromtimestamp(
        timestamp / 1000,
        tz=timezone.utc
    ).isoformat()


def number(value):

    result = float(value)

    if not math.isfinite(result):
        raise ValueError("Invalid numeric value")

    return result


# =========================
# PUBLIC API
# =========================

def request_page(symbol, interval, end_time):

    params = urllib.parse.urlencode({
        "symbol": symbol,
        "productType": PRODUCT_TYPE,
        "granularity": interval,
        "endTime": str(end_time),
        "limit": str(PAGE_LIMIT)
    })

    url = BASE_URL + ENDPOINT + "?" + params

    last_error = None

    for attempt in range(MAX_RETRIES):

        try:

            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "HistoryResearch/1.0",
                    "Accept": "application/json"
                }
            )

            with urllib.request.urlopen(
                request,
                timeout=20
            ) as response:

                result = json.load(response)

            if result.get("code") != "00000":

                raise RuntimeError(
                    str(result)
                )

            data = result.get("data")

            if not isinstance(data, list):
                raise RuntimeError("Invalid response")

            if not data:
                raise RuntimeError("Empty history page")

            time.sleep(REQUEST_DELAY)

            return data

        except Exception as error:

            last_error = error

            delay = min(
                2 ** attempt,
                30
            )

            print(
                "REQUEST RETRY:",
                symbol,
                interval,
                attempt + 1,
                str(error),
                flush=True
            )

            time.sleep(delay)

    raise RuntimeError(
        f"History request failed: {last_error}"
    )


# =========================
# VALIDATE CANDLE
# =========================

def normalize_candle(raw, step):

    if len(raw) < 7:
        raise ValueError("Incomplete candle")

    timestamp = int(raw[0])

    if timestamp <= 0 or timestamp % step != 0:
        raise ValueError("Invalid candle timestamp")

    o = number(raw[1])
    h = number(raw[2])
    l = number(raw[3])
    c = number(raw[4])
    v = number(raw[5])
    q = number(raw[6])

    if min(o, h, l, c) <= 0:
        raise ValueError("Invalid candle price")

    if h < max(o, c, l):
        raise ValueError("Invalid candle high")

    if l > min(o, c, h):
        raise ValueError("Invalid candle low")

    if v < 0 or q < 0:
        raise ValueError("Invalid candle volume")

    return {
        "time": timestamp,
        "open": str(raw[1]),
        "high": str(raw[2]),
        "low": str(raw[3]),
        "close": str(raw[4]),
        "volume": str(raw[5]),
        "quote_volume": str(raw[6])
    }


# =========================
# CSV STORAGE
# =========================

def load_existing(path, step):

    candles = {}

    if not path.exists():
        return candles

    with path.open(
        "r",
        encoding="utf-8",
        newline=""
    ) as file:

        reader = csv.DictReader(file)

        if reader.fieldnames != FIELDS:
            raise RuntimeError(
                f"Invalid CSV header: {path}"
            )

        for row in reader:

            raw = [
                row[field]
                for field in FIELDS
            ]

            candle = normalize_candle(
                raw,
                step
            )

            timestamp = candle["time"]

            if timestamp in candles:

                if candles[timestamp] != candle:

                    raise RuntimeError(
                        "Conflicting duplicate candle"
                    )

            candles[timestamp] = candle

    return candles


def save_csv(path, candles):

    path.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    temporary = path.with_suffix(
        ".tmp"
    )

    with temporary.open(
        "w",
        encoding="utf-8",
        newline=""
    ) as file:

        writer = csv.DictWriter(
            file,
            fieldnames=FIELDS
        )

        writer.writeheader()

        for timestamp in sorted(candles):

            writer.writerow(
                candles[timestamp]
            )

    temporary.replace(path)


# =========================
# DATA INTEGRITY
# =========================

def find_missing(candles, start, end, step):

    return [
        timestamp
        for timestamp in range(start, end, step)
        if timestamp not in candles
    ]


def insert_candle(candles, candle):

    timestamp = candle["time"]

    previous = candles.get(timestamp)

    if previous is not None:

        for field in FIELDS[1:]:

            if number(previous[field]) != number(
                candle[field]
            ):

                raise RuntimeError(
                    f"Conflicting candle: {timestamp}"
                )

        return

    candles[timestamp] = candle


# =========================
# DOWNLOAD HISTORY
# =========================

def download_history(
    symbol,
    interval,
    start,
    end
):

    step = INTERVALS[interval]

    path = DATA_DIR / (
        f"{symbol}_{interval}.csv"
    )

    candles = load_existing(
        path,
        step
    )

    missing = find_missing(
        candles,
        start,
        end,
        step
    )

    expected = (end - start) // step

    print("\n=========================")

    print("SYMBOL:", symbol)
    print("INTERVAL:", interval)
    print("START:", utc_text(start))
    print("END:", utc_text(end))
    print("EXPECTED:", expected)
    print("EXISTING:", expected - len(missing))
    print("MISSING:", len(missing))

    pages = 0

    try:

        while missing:

            newest_missing = missing[-1]

            cursor = newest_missing + step

            raw_page = request_page(
                symbol,
                interval,
                cursor
            )

            added = 0

            for raw in raw_page:

                candle = normalize_candle(
                    raw,
                    step
                )

                timestamp = candle["time"]

                if not start <= timestamp < end:
                    continue

                if timestamp >= cursor:
                    continue

                if timestamp not in candles:
                    added += 1

                insert_candle(
                    candles,
                    candle
                )

            if newest_missing not in candles:

                raise RuntimeError(
                    "Missing candle not returned: "
                    + utc_text(newest_missing)
                )

            if added == 0:

                raise RuntimeError(
                    "Download made no progress"
                )

            pages += 1

            missing = [
                timestamp
                for timestamp in missing
                if timestamp not in candles
            ]

            if pages % 25 == 0 or not missing:

                completed = (
                    expected - len(missing)
                )

                progress = (
                    completed / expected * 100
                )

                print(
                    symbol,
                    interval,
                    f"{progress:.2f}%",
                    f"{completed}/{expected}",
                    flush=True
                )

            if pages % 100 == 0:

                save_csv(
                    path,
                    candles
                )

    finally:

        save_csv(
            path,
            candles
        )

    remaining = find_missing(
        candles,
        start,
        end,
        step
    )

    if remaining:

        raise RuntimeError(
            f"Missing candles: {len(remaining)}"
        )

    print("DATA VALIDATION: PASSED")
    print("EXPECTED CANDLES:", expected)
    print("MISSING CANDLES: 0")
    print("CSV:", path)

    return {
        "symbol": symbol,
        "interval": interval,
        "start": utc_text(start),
        "end_exclusive": utc_text(end),
        "expected_candles": expected,
        "verified_candles": expected,
        "missing_candles": 0,
        "requests": pages,
        "file": str(path),
        "status": "PASSED"
    }


# =========================
# MAIN
# =========================

def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--days",
        type=int,
        default=90
    )

    parser.add_argument(
        "--intervals",
        nargs="+",
        choices=list(INTERVALS),
        default=["5m"]
    )

    parser.add_argument(
        "--symbols",
        nargs="+",
        choices=list(SYMBOLS),
        default=list(SYMBOLS)
    )

    args = parser.parse_args()

    if not 1 <= args.days <= 730:

        raise ValueError(
            "Days must be between 1 and 730"
        )

    DATA_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    now = datetime.now(timezone.utc)

    end = int(
        now.replace(
            hour=0,
            minute=0,
            second=0,
            microsecond=0
        ).timestamp() * 1000
    )

    research_start = (
        end - args.days * 86400000
    )

    download_start = (
        research_start
        - WARMUP_DAYS * 86400000
    )

    report = {
        "source": "Bitget USDT Futures",
        "research_days": args.days,
        "warmup_days": WARMUP_DAYS,
        "research_start": utc_text(
            research_start
        ),
        "research_end_exclusive": utc_text(end),
        "datasets": []
    }

    print("===== HISTORY RESEARCH =====")
    print("TRADING: DISABLED")
    print("PUBLIC MARKET DATA ONLY")

    for symbol in args.symbols:

        for interval in args.intervals:

            result = download_history(
                symbol,
                interval,
                download_start,
                end
            )

            report["datasets"].append(
                result
            )

    report_path = DATA_DIR / "manifest.json"

    with report_path.open(
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            report,
            file,
            indent=2,
            ensure_ascii=False
        )

    total = sum(
        item["verified_candles"]
        for item in report["datasets"]
    )

    print("\n===== DOWNLOAD COMPLETE =====")

    print("TOTAL VERIFIED CANDLES:", total)

    print("ALL DATASETS: PASSED")

    print("MANIFEST:", report_path)


if __name__ == "__main__":

    main()
