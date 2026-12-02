
import math
import unittest

from orb_strategy import (
    opening_range,
    previous_session_levels,
    detect_setup,
    build_orb_plan
)

from risk import (
    ORB_MIN_RR,
    calculate_rr,
    build_risk_plan
)


def candle(index, o, h, l, c):

    return {
        "time": index * 60000,
        "open": o,
        "high": h,
        "low": l,
        "close": c,
        "volume": 100
    }


class TestORB(unittest.TestCase):

    def test_01_opening_range(self):

        candles = [
            candle(0, 100, 101, 99, 100),
            candle(1, 100, 102, 99, 101),
            candle(2, 101, 103, 100, 102),
            candle(3, 102, 103, 98, 99),
            candle(4, 99, 101, 99, 100)
        ]

        result = opening_range(candles, 0)

        self.assertEqual(result["high"], 103)
        self.assertEqual(result["low"], 98)

    def test_02_incomplete_opening_range(self):

        candles = [
            candle(0, 100, 101, 99, 100)
        ]

        with self.assertRaises(ValueError):
            opening_range(candles, 0)

    def test_03_previous_session(self):

        candles = [
            {
                "time": i * 900000,
                "open": 100,
                "high": 105 + i,
                "low": 95 - i,
                "close": 100,
                "volume": 100
            }
            for i in range(26)
        ]

        result = previous_session_levels(
            candles,
            0,
            26 * 900000,
            900000
        )

        self.assertEqual(result["pdh"], 130)
        self.assertEqual(result["pdl"], 70)

    def test_04_long_breakout_retest(self):

        candles = [
            candle(5, 104, 104.5, 103, 104),
            candle(6, 104, 107, 104, 106.8),
            candle(7, 105.2, 107, 104.98, 106.8)
        ]

        result = detect_setup(
            candles, 105, 95
        )

        print("LONG SETUP:", result)

        self.assertEqual(
            result["status"], "CONFIRMED"
        )

        self.assertEqual(
            result["direction"], "LONG"
        )

        self.assertLess(
            result["stop"], result["entry"]
        )

    def test_05_short_breakout_retest(self):

        candles = [
            candle(5, 96, 97, 95.5, 96),
            candle(6, 96, 96, 93, 93.2),
            candle(7, 94.8, 95.02, 93, 93.2)
        ]

        result = detect_setup(
            candles, 105, 95
        )

        print("SHORT SETUP:", result)

        self.assertEqual(
            result["status"], "CONFIRMED"
        )

        self.assertEqual(
            result["direction"], "SHORT"
        )

        self.assertGreater(
            result["stop"], result["entry"]
        )

    def test_06_no_retest(self):

        candles = [
            candle(5, 104, 104.5, 103, 104),
            candle(6, 104, 107, 104, 106.8),
            candle(7, 107, 110, 106, 109)
        ]

        result = detect_setup(
            candles, 105, 95
        )

        self.assertNotEqual(
            result["status"], "CONFIRMED"
        )

    def test_07_false_breakout(self):

        candles = [
            candle(5, 104, 104.5, 103, 104),
            candle(6, 104, 107, 104, 106.8),
            candle(7, 106, 106, 103, 103.5)
        ]

        result = detect_setup(
            candles, 105, 95
        )

        self.assertNotEqual(
            result["status"], "CONFIRMED"
        )

        self.assertGreaterEqual(
            result.get("false_breakouts", 0), 1
        )

    def test_08_recent_signal(self):

        candles = [
            candle(5, 104, 104.5, 103, 104),
            candle(6, 104, 107, 104, 106.8),
            candle(7, 105.2, 107, 104.98, 106.8),
            candle(8, 107, 110, 106, 109)
        ]

        result = detect_setup(
            candles, 105, 95
        )

        self.assertEqual(
            result["status"], "CONFIRMED"
        )

        self.assertEqual(
            result["direction"], "LONG"
        )

        self.assertAlmostEqual(
            result["entry"], 106.8
        )

    def test_08b_expired_signal(self):

        candles = [
            candle(5, 104, 104.5, 103, 104),
            candle(6, 104, 107, 104, 106.8),
            candle(7, 105.2, 107, 104.98, 106.8),
            candle(8, 107, 110, 106, 109),
            candle(9, 109, 112, 108, 111)
        ]

        result = detect_setup(
            candles, 105, 95
        )

        self.assertNotEqual(
            result["status"], "CONFIRMED"
        )

    def test_08c_invalidated_signal(self):

        candles = [
            candle(5, 104, 104.5, 103, 104),
            candle(6, 104, 107, 104, 106.8),
            candle(7, 105.2, 107, 104.98, 106.8),
            candle(8, 106.8, 107, 103, 104)
        ]

        result = detect_setup(
            candles, 105, 95
        )

        self.assertNotEqual(
            result["status"], "CONFIRMED"
        )

    def test_09_long_risk_plan(self):

        plan = build_risk_plan(
            entry=100,
            stop=99,
            direction="LONG",
            risk_budget=5,
            max_notional=14500,
            required_rr=ORB_MIN_RR
        )

        self.assertLessEqual(
            plan["estimated_loss"], 5 + 1e-8
        )

        self.assertTrue(
            math.isclose(
                plan["net_rr"],
                ORB_MIN_RR,
                abs_tol=1e-8
            )
        )

        self.assertGreater(
            plan["estimated_cost"], 0
        )

        print("LONG RISK PLAN:", plan)

    def test_10_short_risk_plan(self):

        plan = build_risk_plan(
            entry=100,
            stop=101,
            direction="SHORT",
            risk_budget=5,
            max_notional=14500,
            required_rr=ORB_MIN_RR
        )

        self.assertLessEqual(
            plan["estimated_loss"], 5 + 1e-8
        )

        self.assertTrue(
            math.isclose(
                plan["net_rr"],
                ORB_MIN_RR,
                abs_tol=1e-8
            )
        )

        print("SHORT RISK PLAN:", plan)

    def test_11_orb_plan(self):

        setup = {
            "status": "CONFIRMED",
            "direction": "LONG",
            "entry": 106.8,
            "stop": 104.9
        }

        plan = build_orb_plan(
            setup,
            risk_budget=5,
            max_notional=14500
        )

        self.assertIsNotNone(plan)

        self.assertLessEqual(
            plan["estimated_loss"], 5 + 1e-8
        )

        self.assertGreaterEqual(
            plan["net_rr"] + 1e-8,
            ORB_MIN_RR
        )


if __name__ == "__main__":

    print("===== ORB V3.2 UNIT TEST =====")
    print("SYNTHETIC MARKET DATA ONLY")
    print("NO ORDER EXECUTION")

    unittest.main(verbosity=2)
