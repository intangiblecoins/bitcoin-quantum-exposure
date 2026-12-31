#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""The parts of the daily history that need no BigQuery: which block ends a UTC day, the definition applied to the
selftest's twenty-output chain, the change-per-block SQL's shape, and the comparison with a scan.

(`python3 -m quantum_exposure.history ... selftest` runs the SQL itself against the same definition, in BigQuery.)

    python3 -B tests/test_history.py
"""
import datetime as dt
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from quantum_exposure import history as qh, scan  # noqa: E402

UTC = dt.timezone.utc


def t(day, hour, minute=0):
    return dt.datetime(2020, 1, day, hour, minute, tzinfo=UTC)


class DayEnds(unittest.TestCase):
    def test_the_last_block_before_midnight(self):
        blocks = [(0, t(1, 1)), (1, t(1, 12)), (2, t(1, 23, 59)), (3, t(2, 0)), (4, t(2, 18)), (5, t(4, 3))]
        self.assertEqual([(d.isoformat(), h) for d, h, _ts in qh.day_ends(blocks, 5)],
                         [("2020-01-01", 2), ("2020-01-02", 4), ("2020-01-04", 5)])          # a day with no block has no row

    def test_block_times_step_back_but_heights_never_do(self):
        # block 3 is timed on day 1, after block 2 on day 2 was found: day 1 ends at block 3, the highest seen so far
        blocks = [(0, t(1, 1)), (1, t(1, 20)), (2, t(2, 0, 5)), (3, t(1, 23, 58)), (4, t(2, 9))]
        ends = qh.day_ends(blocks, 4)
        self.assertEqual([(d.isoformat(), h) for d, h, _ts in ends], [("2020-01-01", 3), ("2020-01-02", 4)])
        self.assertEqual([h for _d, h, _ts in ends], sorted(h for _d, h, _ts in ends))

    def test_the_as_of_block_bounds_it(self):
        blocks = [(0, t(1, 1)), (1, t(1, 12)), (2, t(2, 3)), (3, t(2, 9))]
        self.assertEqual([h for _d, h, _ts in qh.day_ends(blocks, 2)], [1, 2])
        self.assertEqual([h for _d, h, _ts in qh.day_ends(blocks, 3)], [1, 3])


class Definition(unittest.TestCase):
    def test_the_oracles_end_state_by_hand(self):
        self.assertEqual(qh.oracle(qh.SYN_H), qh.END_STATE)

    def test_the_oracle_block_by_block(self):
        self.assertEqual(qh.oracle(1)[("p2pk", True)], (1, 50))                  # e, the first output
        self.assertEqual(qh.oracle(4)[("keyhash", False)], (4, 62))              # a, b, d, r: no address has spent yet
        self.assertEqual(qh.oracle(5)[("keyhash", True)], (1, 20))               # A1 spends a: b flips
        self.assertEqual(qh.oracle(5)[("keyhash", False)], (3, 35))              # d, r, s
        self.assertEqual(qh.oracle(6)[("scripthash", True)], (1, 13))            # S1 spends j: k flips
        self.assertEqual(qh.oracle(8)[("scripthash", True)], (0, 0))             # k spent
        self.assertEqual(qh.oracle(9)[("p2pk", True)], (1, 6))                   # e spent, p created
        self.assertEqual(qh.oracle(10)[("keyhash", True)], (3, 33))              # A2 spends d: q flips; b, c, q
        for h in range(1, qh.SYN_H + 1):
            self.assertEqual(set(qh.oracle(h)), set(qh.STATES))
            self.assertEqual(qh.oracle(h)[("other", False)][0], 1 if h >= 2 else 0)   # the nonstandard output; never OP_RETURN

    def test_states_are_the_scans(self):
        self.assertEqual(qh.STATES, scan.OUT_STATES)
        self.assertEqual(len(qh.STATES), 8)
        self.assertNotIn(("other", True), qh.STATES)
        for c in ("p2pk", "p2tr", "multisig"):
            self.assertNotIn((c, False), qh.STATES)                              # a key in the output is never hidden


class Sql(unittest.TestCase):
    def setUp(self):
        qh.configure("proj", "ds")

    def test_the_change_table_is_bounded_three_times(self):
        q = qh.sql_events(980948)
        self.assertEqual(q.count("block_number <= 980948"), 3)                   # first spends, spends, outputs
        self.assertIn("COALESCE(o.type, '') != 'nulldata' AND o.value > 0", q)
        self.assertIn("GREATEST(o.c_h, fs.f_h)", q)                              # never exposed before the output exists
        self.assertIn("CREATE OR REPLACE TABLE `proj.ds.qx_events` AS", q)

    def test_levels_bucket_by_the_first_height_that_sees_a_change(self):
        q = qh.sql_levels([10, 20, 30])
        self.assertIn("RANGE_BUCKET(h - 1, [10,20,30])", q)
        self.assertIn("WHERE h <= 30", q)


class AgainstScan(unittest.TestCase):
    def doc(self):
        return {"height": 11, "summary": {"funded_btc": (33 + 5 + 9 + 9 + 3 + 7 + 6 + 17) / 1e8},      # bare multisig twice
                "breakdown": [{"dimension": "cause", "key": k, "btc": v / 1e8} for k, v in
                              (("p2pk", 6), ("p2tr", 7), ("multisig", 18), ("keyhash", 33), ("scripthash", 0))],
                "outputs": [{"cls": c, "exposed": e, "n": n, "sat": s} for (c, e), (n, s) in qh.END_STATE.items()]}

    def test_the_selftest_chain_agrees_with_its_own_scan(self):
        self.assertEqual(qh.against_scan(qh.END_STATE, self.doc()), [])

    def test_each_difference_is_named(self):
        d = self.doc()
        d["breakdown"][3]["btc"] = 1.0
        self.assertTrue(any("exposed keyhash" in b for b in qh.against_scan(qh.END_STATE, d)))
        d = self.doc()
        d["summary"]["funded_btc"] += 1.0
        self.assertTrue(any("outside bare multisig" in b for b in qh.against_scan(qh.END_STATE, d)))
        d = self.doc()
        d["outputs"][0]["n"] += 1
        self.assertTrue(any(b.startswith("outputs ") for b in qh.against_scan(qh.END_STATE, d)))


if __name__ == "__main__":
    unittest.main(verbosity=1)
