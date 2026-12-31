#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""The cube's arithmetic on a hand-made cube, and the scan's SQL and guards.

  1. cube.py: bands, the activity bucket's edges (365 days exactly is still year 0), every filter, the block-space
     model by hand, what makes a cube malformed, and against_scan in BOTH directions (it passes a cube that re-adds
     and names each way one can fail to).
  2. scan.py applies the module, not a copy: its cube SQL is built from the module's band floors, year and cap; both
     builds are bounded to the as-of block; the guards refuse a holed dataset and phantom supply, and do not refuse
     a dataset that is merely behind the chain.

    python3 -B tests/test_cube.py
"""
import decimal
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from quantum_exposure import cube as qc, scan  # noqa: E402

SAT = qc.SAT
C = qc.cell


def cube():
    return [C("p2pk", True, 2, -1, 10, 10, 500 * SAT),          # key in the output, never spent
            C("p2pkh", True, 0, 0, 100, 300, 40 * SAT),          # reused, spent within a year
            C("p2pkh", True, 1, 1, 20, 50, 60 * SAT),            # reused, 1 to 2 years ago
            C("p2pkh", True, 3, 10, 2, 4, 700 * SAT),            # reused, 10+ years ago
            C("p2pkh", False, 0, -1, 1000, 1500, 90 * SAT),      # never spent: hidden
            C("p2wpkh", True, 4, 4, 1, 9, 2000 * SAT),
            C("p2wpkh", False, 2, -1, 30, 60, 900 * SAT),
            C("p2tr", True, 0, -1, 400, 5000, 12 * SAT),
            C("multisig", True, 0, -1, 30, 10, 1 * SAT),
            C("other", False, 0, -1, 2, 20, 3 * SAT)]


class Pure(unittest.TestCase):
    def test_bands(self):
        self.assertEqual([qc.band_of(v) for v in (0, SAT - 1, SAT, 10 * SAT - 1, 10 * SAT, 100 * SAT, 1000 * SAT - 1, 1000 * SAT, 10 ** 15)],
                         [0, 0, 1, 1, 2, 3, 3, 4, 4])
        self.assertEqual(len(qc.BANDS), 5)
        self.assertEqual([i for i, _n in qc.BAND_FILTERS], [0, 1, 2, 3, 4])

    def test_activity_bucket_edges(self):
        y = qc.YEAR_S
        self.assertEqual(y, 365 * 86400)
        self.assertEqual(qc.act_of(None), qc.ACT_NEVER)
        self.assertEqual([qc.act_of(s) for s in (0, 1, y - 1, y, y + 1, 2 * y, 2 * y + 1, 10 * y, 10 * y + 1, 40 * y)],
                         [0, 0, 0, 0, 1, 1, 2, 9, 10, 10])          # a spend exactly 365 days ago is still "within a year"

    def test_filters(self):
        c = cube()
        self.assertEqual(len(qc.select(c)), len(c))
        self.assertEqual({x["stype"] for x in qc.select(c, types=["p2pkh"])}, {"p2pkh"})
        self.assertEqual(sum(x["sat"] for x in qc.select(c, min_band=3)), 2700 * SAT)
        self.assertEqual(sum(x["sat"] for x in qc.select(c, activity="never")), (500 + 90 + 900 + 12 + 1 + 3) * SAT)
        self.assertEqual(sum(x["sat"] for x in qc.select(c, activity="active", years=1)), 40 * SAT)
        self.assertEqual(sum(x["sat"] for x in qc.select(c, activity="active", years=2)), 100 * SAT)
        self.assertEqual(sum(x["sat"] for x in qc.select(c, activity="inactive", years=1)), 2760 * SAT)
        self.assertEqual(sum(x["sat"] for x in qc.select(c, activity="inactive", years=5)), 700 * SAT)
        self.assertEqual(sum(x["sat"] for x in qc.select(c, activity="inactive", years=10)), 700 * SAT)
        for bad in (dict(years=0), dict(years=11), dict(activity="sometimes")):
            with self.assertRaises(ValueError):
                qc.select(c, **bad)

    def test_active_and_inactive_split_the_spent_at_every_line(self):
        c = cube()
        spent = sum(x["sat"] for x in c if x["act"] >= 0)
        for y in range(1, qc.ACT_MAX + 1):
            a = sum(x["sat"] for x in qc.select(c, activity="active", years=y))
            i = sum(x["sat"] for x in qc.select(c, activity="inactive", years=y))
            self.assertEqual(a + i, spent, y)

    def test_kpis(self):
        k = qc.kpis(cube())
        self.assertEqual(k["supply_sat"], 4306 * SAT)
        self.assertEqual(k["exposed_sat"], 3313 * SAT)
        self.assertEqual((k["exposed_addrs"], k["exposed_n"]), (563, 5383))
        k1 = qc.kpis(cube(), min_band=1)
        self.assertEqual((k1["supply_sat"], k1["exposed_sat"]), (4160 * SAT, 3260 * SAT))

    def test_the_migration_model_by_hand(self):
        c = cube()
        exp = [x for x in c if x["exposed"]]
        vb = (10 * 114.0 + 10 * 53.5                    # p2pk: 10 inputs, 10 addresses
              + (300 + 50 + 4) * 147.75 + (100 + 20 + 2) * 53.5
              + 9 * 67.75 + 1 * 53.5
              + 5000 * 57.55 + 400 * 53.5
              + 10 * 115.0 + 10 * 53.5)                 # bare multisig: one transaction an OUTPUT, not one a key slot
        self.assertAlmostEqual(qc.migration_vb(exp), vb, places=6)
        self.assertAlmostEqual(qc.kpis(c)["migrate_blocks"], vb / 1_000_000, places=9)
        self.assertAlmostEqual(qc.kpis(c)["migrate_days"], vb / 1_000_000 / 144, places=9)
        self.assertEqual(qc.blocks_for(2_000_000, share=0.25), 8.0)
        self.assertEqual((qc.SHELL_VB, qc.BLOCK_VB, qc.BLOCKS_PER_DAY), (53.5, 1_000_000, 144))
        self.assertEqual(set(qc.IN_VB), set(qc.TYPE_KEYS))

    def test_by_type_rows(self):
        rows = {r["stype"]: r for r in qc.by_type(cube(), years=2)}
        self.assertEqual(list(r["stype"] for r in qc.by_type(cube())), list(qc.TYPE_KEYS))
        p = rows["p2pkh"]
        self.assertEqual((p["never_sat"], p["active_sat"], p["inactive_sat"], p["hidden_sat"]),
                         (0, 100 * SAT, 700 * SAT, 90 * SAT))
        self.assertEqual(rows["p2pk"]["never_sat"], 500 * SAT)
        self.assertEqual(rows["p2sh"], {**rows["p2sh"], "never_sat": 0, "inactive_sat": 0, "active_sat": 0, "hidden_sat": 0})
        for r in qc.by_type(cube()):
            mine = [x for x in cube() if x["stype"] == r["stype"]]
            self.assertEqual(r["never_sat"] + r["inactive_sat"] + r["active_sat"] + r["hidden_sat"], sum(x["sat"] for x in mine))

    def test_what_makes_a_cube_malformed(self):
        self.assertEqual(qc.problems(cube()), [])
        for bad, why in ((C("other", True, 0, -1, 1, 1, 1), "an exposed cell of type other"),
                         (C("p2tr", False, 0, -1, 1, 1, 1), "a hidden cell of type p2tr"),
                         (C("p2pkh", True, 0, -1, 1, 1, 1), "an exposed p2pkh cell on addresses that never spent"),
                         (C("p2wsh", False, 0, 3, 1, 1, 1), "a hidden p2wsh cell on addresses that have spent"),
                         (C("p2xx", True, 0, 0, 1, 1, 1), "unknown script type"),
                         (C("p2pk", True, 5, -1, 1, 1, 1), "band 5 out of range"),
                         (C("p2pk", True, 0, 11, 1, 1, 1), "activity 11 out of range"),
                         (C("p2pk", True, 0, -2, 1, 1, 1), "activity -2 out of range"),
                         (C("p2pk", True, 0, -1, 1, -1, 1), "a negative figure"),
                         (cube()[0], "duplicate cell")):
            got = qc.problems(cube() + [bad])
            self.assertTrue(any(why in g for g in got), f"{why}: {got}")

    def test_against_scan_passes_what_re_adds_and_names_each_miss(self):
        c = cube()
        ref = dict(funded_sat=4306 * SAT, exposed_sat=3313 * SAT, exposed_addrs=563,
                   by_cause={"p2pk": 500 * SAT, "p2tr": 12 * SAT, "multisig": 1 * SAT, "keyhash": 2800 * SAT, "scripthash": 0},
                   tiers={1: (33, 3260 * SAT), 2: (13, 3200 * SAT), 3: (3, 2700 * SAT), 4: (1, 2000 * SAT)},
                   never_sat=513 * SAT)
        self.assertEqual(qc.against_scan(c, **ref), [])
        for key, wrong, why in (("funded_sat", 4306 * SAT + 1, "supply:"), ("exposed_sat", 3313 * SAT - 1, "exposed supply:"),
                                ("exposed_addrs", 564, "exposed addresses:"), ("never_sat", 513 * SAT + 5, "never spent")):
            got = qc.against_scan(c, **{**ref, key: wrong})
            self.assertEqual(len(got), 1, got)
            self.assertIn(why, got[0])
        self.assertIn("exposed keyhash", qc.against_scan(c, **{**ref, "by_cause": {**ref["by_cause"], "keyhash": 1}})[0])
        self.assertIn("bands 2+", qc.against_scan(c, **{**ref, "tiers": {**ref["tiers"], 2: (13, 1)}})[0])
        self.assertIn("exposed addresses in bands 3+", qc.against_scan(c, **{**ref, "tiers": {**ref["tiers"], 3: (4, 2700 * SAT)}})[0])
        self.assertEqual(qc.against_scan(c, **{**ref, "funded_sat": 4306 * SAT + 2}, tol_sat=2), [])       # a float's rounding, no more
        self.assertEqual(len(qc.against_scan(c, **{**ref, "funded_sat": 4306 * SAT + 3}, tol_sat=2)), 1)
        self.assertEqual(qc.against_scan(c), [])                                 # nothing given, nothing judged


class ScanSql(unittest.TestCase):
    """the scan applies the module, never a copy of its numbers"""

    def setUp(self):
        scan.configure("proj", "ds")

    def test_the_cube_sql_is_built_from_the_module(self):
        sql = scan.cube_sql()
        for lo in qc.BAND_FLOORS[1:]:
            self.assertIn(f"band_bal >= {lo} THEN", sql)
        self.assertIn(f"LEAST({qc.ACT_MAX}, DIV(GREATEST(TIMESTAMP_DIFF(", sql)
        self.assertIn(f"- 1, 0), {qc.YEAR_S}))", sql)
        self.assertIn(f"{qc.ACT_NEVER}) AS act", sql)
        self.assertEqual(sorted(set(re.findall(r"STRUCT\((?:IF\(bech, '(\w+)', '(\w+)'\)|'(\w+)')", sql)) - {("", "", "")}),
                         sorted({("p2wpkh", "p2pkh", ""), ("p2wsh", "p2sh", ""), ("", "", "p2pk"), ("", "", "p2tr"),
                                 ("", "", "multisig"), ("", "", "other")}))
        self.assertIn("`proj.ds.qr_utxo` u LEFT JOIN `proj.ds.qr_inputs` i USING(addr)", sql)

    def test_builds_are_bounded_to_the_as_of_block(self):
        # the scan must be exactly the unspent set as of the block it records: both builds carry the bound, and the
        # spends that make an output "spent" are bounded too (an output spent AFTER h is unspent as of h)
        u, i = scan.build_utxo_sql(969861), scan.build_inputs_sql(969861)
        self.assertIn("o.block_number <= 969861", u)
        self.assertRegex(u, r"FROM `bigquery-public-data\.crypto_bitcoin\.inputs` WHERE block_number <= 969861\) i")
        self.assertIn("WHERE block_number <= 969861 GROUP BY a", i)
        self.assertIn("COALESCE(o.type, '') != 'nulldata'", u)          # OP_RETURN is out of the denominator
        self.assertIn("CONCAT('noaddr:'", u)                            # outputs without an address stay in it

    def test_main_refuses_before_the_paid_build(self):
        # structural (a commented-out gate would still pass this; the behavior is pinned below)
        with open(scan.__file__, encoding="utf-8") as f:
            src = f.read()
        main = src[src.index("def main("):]
        self.assertLess(main.index("pre, _ = validate_scan("), main.index("build(state["))
        now_line = "NOW_SQL = f\"TIMESTAMP '{state['max_ts'].astimezone(datetime.timezone.utc):%Y-%m-%d %H:%M:%S+00}'\""
        self.assertIn(now_line, main)                                   # "now" is the as-of block's own time
        self.assertLess(main.index(now_line), main.index("s, bd = analyze()"))

    def test_scan_refs_feed_against_scan(self):
        s = {"funded_btc": 4306.0, "union_loose_btc": 3313.0, "union_loose_addrs": 563}
        bd = [("cause", "p2pk", "", 10, 500.0), ("cause", "p2tr", "", 400, 12.0), ("cause", "multisig", "", 30, 1.0),
              ("cause", "keyhash", "", 123, 2800.0), ("cause", "scripthash", "", 0, 0.0),
              ("activity", "never", "", 440, 513.0), ("activity", "inactive", "", 23, 2760.0), ("activity", "active", "", 100, 40.0),
              ("balance_tier", "1", "", 33, 3260.0), ("balance_tier", "10", "", 13, 3200.0),
              ("balance_tier", "100", "", 3, 2700.0), ("balance_tier", "1k", "", 1, 2000.0)]
        self.assertEqual(qc.against_scan(cube(), **scan.scan_refs(s, bd)), [])
        bd[9] = ("balance_tier", "10", "", 14, 3200.0)                   # control: one tier's address count off by one
        self.assertEqual(len(qc.against_scan(cube(), **scan.scan_refs(s, bd))), 1)


NODE = dict(node_total_btc=20_091_666.75, node_height=969_406)
CLEAN = dict(funded_btc=20_091_700.0, bq_height=969_416, missing_blocks=0, dup_blocks=0, tx_gap_blocks=0)


def judge(**over):
    return scan.validate_scan(**{**CLEAN, **NODE, **over})


class Guards(unittest.TestCase):
    """every assertion has a control: the same inputs with ONE field moved across the threshold flip the verdict"""

    def test_clean_scan_passes_and_reports_its_offset(self):
        reasons, warnings = judge()
        self.assertEqual(reasons, [])
        self.assertTrue(any("minus the node's total" in w for w in warnings))

    def test_missing_blocks_refuse_even_with_a_perfect_supply_match(self):
        reasons, _ = judge(missing_blocks=1)
        self.assertEqual(len(reasons), 1)
        self.assertIn("missing 1 height", reasons[0])
        self.assertEqual(judge(missing_blocks=0)[0], [])

    def test_duplicate_heights_refuse(self):
        reasons, _ = judge(dup_blocks=3)
        self.assertEqual(len(reasons), 1)
        self.assertIn("duplicate", reasons[0])

    def test_transaction_count_gaps_refuse(self):
        reasons, _ = judge(tx_gap_blocks=2)
        self.assertEqual(len(reasons), 1)
        self.assertIn("transactions", reasons[0])
        self.assertEqual(judge(tx_gap_blocks=0)[0], [])

    def test_phantom_supply_refuses_and_names_the_mechanism(self):
        reasons, _ = judge(funded_btc=21_068_315.0)              # the shape of a scan over the 2026 hole
        self.assertEqual(len(reasons), 1)
        self.assertIn("exceeds the node's UTXO total", reasons[0])
        self.assertIn("spent coins are being counted as unspent", reasons[0])

    def test_tolerance_boundary_is_exact(self):
        base = NODE["node_total_btc"] + scan.SUBSIDY_BTC * (CLEAN["bq_height"] - NODE["node_height"])
        at_limit = base + scan.FUNDED_TOLERANCE_BTC
        self.assertEqual(judge(funded_btc=at_limit)[0], [])
        self.assertEqual(len(judge(funded_btc=at_limit + 0.01)[0]), 1)

    def test_lag_adjustment_allows_blocks_the_dataset_has_and_the_node_reading_predates(self):
        lead = 400
        funded = NODE["node_total_btc"] + scan.FUNDED_TOLERANCE_BTC + scan.SUBSIDY_BTC * lead
        self.assertEqual(judge(funded_btc=funded, bq_height=NODE["node_height"] + lead)[0], [])
        self.assertEqual(len(judge(funded_btc=funded, bq_height=NODE["node_height"])[0]), 1)

    def test_no_node_reference_warns_instead_of_judging(self):
        reasons, warnings = judge(funded_btc=21_068_315.0, node_total_btc=None, node_height=None)
        self.assertEqual(reasons, [])
        self.assertTrue(any("guard was skipped" in w for w in warnings))
        self.assertEqual(len(judge(funded_btc=21_068_315.0)[0]), 1)

    def test_dataset_behind_the_chain_is_warned_about_not_refused(self):
        reasons, warnings = judge(funded_btc=NODE["node_total_btc"] - 50_000, bq_height=NODE["node_height"] - 1_300)
        self.assertEqual(reasons, [])
        self.assertTrue(any("BELOW the node's total" in w for w in warnings))

    def test_decimal_sums_are_accepted(self):
        # outputs.value is NUMERIC in the public dataset, so the supply arrives as decimal.Decimal
        self.assertEqual(judge(funded_btc=decimal.Decimal("20091700.00000000"))[0], [])
        self.assertEqual(len(judge(funded_btc=decimal.Decimal("21068315.0"))[0]), 1)

    def test_pre_build_call_shape_refuses_on_completeness_alone(self):
        self.assertEqual(scan.validate_scan(0.0, 969_416, 0, 0, 0)[0], [])
        self.assertEqual(len(scan.validate_scan(0.0, 969_416, 2_119, 0, 0)[0]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=1)
