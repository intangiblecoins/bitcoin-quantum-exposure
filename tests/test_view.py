#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""The explorer's two twins: quantum_exposure/view.py (Python) and explorer/qx.js (the page's script).

Both are run over a grid of 640 filters, on a hand-made cube and on every published cube, and must give the same
numbers and the same strings. The script runs in node; without node the twin tests are skipped and say so.

    python3 -B tests/test_view.py
"""
import json
import math
import os
import re
import shutil
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from quantum_exposure import cube as qc, scan, view  # noqa: E402

SAT = qc.SAT
C = qc.cell
with open(os.path.join(ROOT, "explorer", "qx.js"), encoding="utf-8") as _f:
    QX_JS = _f.read()
FILTER_GRID = [dict(stype=t, band=b, act=a, years=y)
               for t in ("", "p2pk", "p2pkh", "p2wpkh", "p2wsh", "p2tr", "multisig", "other")
               for b in (0, 1, 2, 4) for a in ("all", "never", "inactive", "active") for y in (1, 2, 4, 7, 10)]


def hand_cube():
    return [C("p2pk", True, 2, -1, 34_000, 34_000, 1_700_000 * SAT),
            C("p2pkh", True, 0, 0, 900_000, 2_000_000, 300_000 * SAT),
            C("p2pkh", True, 2, 3, 40_000, 90_000, 500_000 * SAT),
            C("p2pkh", False, 1, -1, 5_000_000, 9_000_000, 3_400_000 * SAT),
            C("p2sh", True, 1, 6, 20_000, 30_000, 600_000 * SAT),
            C("p2sh", False, 0, -1, 2_000_000, 3_000_000, 2_000_000 * SAT),
            C("p2wpkh", True, 3, 2, 30_000, 70_000, 1_200_000 * SAT),
            C("p2wpkh", True, 0, 1, 700_000, 1_100_000, 200_000 * SAT),
            C("p2wpkh", False, 2, -1, 9_000_000, 20_000_000, 7_900_000 * SAT),
            C("p2wsh", True, 4, 10, 300, 900, 500_000 * SAT),
            C("p2wsh", False, 3, -1, 60_000, 90_000, 1_500_000 * SAT),
            C("p2tr", True, 0, -1, 4_000_000, 60_000_000, 120_000 * SAT),
            C("p2tr", True, 1, 0, 50_000, 80_000, 48_000 * SAT),
            C("multisig", True, 0, -1, 900_000, 450_000, 132 * SAT),
            C("other", False, 0, -1, 200_000, 300_000, 2_868 * SAT)]


def published_cubes():
    d = os.path.join(ROOT, "data")
    return [scan.read_cube(os.path.join(d, n)) for n in sorted(os.listdir(d)) if re.fullmatch(r"cube_\d+\.csv", n)]


def run_js(prog):
    node = shutil.which("node")
    out = subprocess.run([node, "-e", prog], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-600:]
    return json.loads(out.stdout)


class Model(unittest.TestCase):
    def test_the_model_is_the_cube_and_the_module_constants(self):
        m = view.model(hand_cube())
        self.assertEqual([t[0] for t in m["types"]], list(qc.TYPE_KEYS))
        self.assertEqual(m["vb"], [qc.IN_VB[k] for k in qc.TYPE_KEYS])
        self.assertEqual((m["shell"], m["block"], m["perday"]), (qc.SHELL_VB, qc.BLOCK_VB, qc.BLOCKS_PER_DAY))
        self.assertEqual(len(m["c"]), len(hand_cube()))
        self.assertEqual(sum(c[6] for c in m["c"]), sum(c["sat"] for c in hand_cube()))
        self.assertEqual(sorted(m), ["block", "c", "perday", "shell", "states", "types", "vb"])      # totals by class: nothing else

    def test_python_view_is_the_cubes_arithmetic(self):
        cells = hand_cube()
        m = view.model(cells)
        for f in FILTER_GRID:
            v = view.view(m, **f)
            k = qc.kpis(cells, types=[f["stype"]] if f["stype"] else None, min_band=f["band"], activity=f["act"], years=f["years"])
            self.assertEqual(v["supply"], f"{math.floor(k['supply_sat'] / 1e8 + 0.5):,} BTC", f)
            self.assertEqual(v["eaddrs"], f"{k['exposed_addrs']:,}", f)
        v = view.view(m, band=1, act="inactive", years=5)
        self.assertEqual((v["supply"], v["exposed"]), ("1,100,000 BTC", "1,100,000 BTC"))     # P2SH at 6 years + P2WSH at 10+
        v = view.view(m, act="active", years=4)
        self.assertEqual(v["exposed"], "2,248,000 BTC")                      # 300,000 + 500,000 + 1,200,000 + 200,000 + 48,000
        v = view.view(m, stype="p2tr", act="never")
        self.assertEqual((v["exposed"], v["eaddrs"]), ("120,000 BTC", "4,000,000"))

    def test_a_half_rounds_up(self):
        # Python's own rounding is half to even (round(0.5) = 0); the script's is half up. The twin must match the script
        self.assertEqual([view._int(x) for x in (0.5, 1.5, 2.5, 1234.5)], ["1", "2", "3", "1,235"])
        self.assertEqual([view._fix1(x) for x in (0.25, 0.35, 12.25, 1000.05)], ["0.3", "0.4", "12.3", "1,000.1"])

    def test_the_script_only_computes(self):
        for dom in ("document", "window", "getElementById", "querySelector", "fetch(", "XMLHttpRequest"):
            self.assertNotIn(dom, QX_JS, f"the arithmetic touches {dom}")


@unittest.skipUnless(shutil.which("node"), "node is not installed: the script twin was NOT run")
class Twins(unittest.TestCase):
    def twins(self, cells):
        m = view.model(cells)
        prog = (QX_JS + "\nvar m = " + json.dumps(m) + ";\nvar g = " + json.dumps(
            [dict(type=f["stype"], band=f["band"], act=f["act"], years=f["years"]) for f in FILTER_GRID])
            + ";\nconsole.log(JSON.stringify(g.map(function (f) { return QX.view(m, f); })));\n")
        got = run_js(prog)
        self.assertEqual(len(got), len(FILTER_GRID))
        seen = set()
        for f, js in zip(FILTER_GRID, got):
            py = view.view(m, **f)
            for k in ("supply", "supplySub", "exposed", "exposedSub", "eaddrs", "eaddrsSub", "blocks", "blocksSub"):
                self.assertEqual(js[k], py[k], f"{k} under {f}")
            self.assertEqual(len(js["rows"]), 8)
            for a, b in zip(js["rows"], py["rows"]):
                self.assertEqual((a["num"], a["pct"], a["tips"]), (b["num"], b["pct"], b["tips"]), f)
                for x, y in zip(a["w"], b["w"]):
                    self.assertAlmostEqual(x, y, places=9)
            seen.add(py["exposed"])
        return seen

    def test_the_twins_agree_on_a_hand_made_cube(self):
        self.assertGreater(len(FILTER_GRID), 600)
        self.assertGreater(len(self.twins(hand_cube())), 25)          # the grid moves the answer: it is not one view 640 times

    def test_the_twins_agree_on_every_published_cube(self):
        cubes = published_cubes()
        self.assertTrue(cubes, "no data/cube_<height>.csv")
        for cells in cubes:
            self.assertGreater(len(self.twins(cells)), 25)

    def test_a_half_rounds_up_in_the_script_too(self):
        m = view.model([C("p2tr", True, 0, -1, 3, 5, SAT // 2), C("p2pkh", False, 0, -1, 1, 1, 5 * SAT // 2),
                        C("p2wpkh", True, 1, 0, 1, 1, 7 * SAT // 2)])
        prog = (QX_JS + "\nvar m = " + json.dumps(m) + ";\nconsole.log(JSON.stringify(["
                + ", ".join(f"QX.view(m, {{type: '{t}', band: 0, act: 'all', years: 1}})" for t in ("p2tr", "p2pkh", "p2wpkh", ""))
                + "]));\n")
        got = run_js(prog)
        self.assertEqual([g["supply"] for g in got], ["1 BTC", "3 BTC", "4 BTC", "7 BTC"])      # 0.5, 2.5, 3.5, 6.5: each up
        for t, js in zip(("p2tr", "p2pkh", "p2wpkh", ""), got):
            py = view.view(m, stype=t)
            self.assertEqual((js["supply"], js["exposed"], js["exposedSub"]), (py["supply"], py["exposed"], py["exposedSub"]), t)
            self.assertEqual([r["num"] for r in js["rows"]], [r["num"] for r in py["rows"]], t)


if __name__ == "__main__":
    unittest.main(verbosity=1)
