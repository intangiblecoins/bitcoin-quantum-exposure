#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Check everything in this repository that can be checked without BigQuery. Standard library only.

    python3 verify.py            # exit 0 = every check passed
    python3 verify.py --figures  # also print the figures the README quotes

  1. data/SHA256SUMS matches every data file, and names every data file.
  2. Each cube is well formed (cube.problems) and re-adds, to the satoshi within a float's rounding, to the weekly
     scan of its own block: supply, exposed supply, exposed addresses, the five causes, the four balance tiers and
     the never-spent tier.
  3. The weekly scans are consistent with themselves: heights rise; the causes sum to the exposed supply; the three
     activity tiers sum to it; the balance tiers nest; exposed is no more than the whole-balance figure, which is
     no more than the supply; and no scan counts more unspent bitcoin than had been issued at its block (plus the
     value bare multisig attributes to more than one key). The last check is the one a holed dataset fails.
  4. The daily output series: exactly the eight allowed states at every block, nothing negative, dates and heights
     rising, never more value than issued, the genesis block's one output, and equality with the weekly scan
     wherever both exist at the same block (exposed bitcoin by cause; supply outside bare multisig).
  5. Each cube against the output series at its block: outputs and value by class and state.
  6. The migration model's constants are the measured means in data/input_sizes_978754.json.
  7. explorer/index.html is what tools/build_explorer.py makes from the newest cube.
  8. Every figure the README quotes is the figure the data gives.
  9. The unit tests pass (tests/; the script twin needs node and is reported as skipped without it).
"""
import csv
import gzip
import hashlib
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
from quantum_exposure import cube as qc, scan, history  # noqa: E402

D = os.path.join(ROOT, "data")
BTC_TOL = 1e-4                     # the scans' figures are doubles of satoshi sums
MULTISIG_SLACK_BTC = 300           # bare-multisig value attributed to each key, and the coinbases the dataset keeps
CAUSES = ("p2pk", "p2tr", "multisig", "keyhash", "scripthash")
TIERS = ("ge1", "ge10", "ge100", "ge1000")
FAILS, CHECKS = [], [0]


def check(ok, what):
    CHECKS[0] += 1
    if not ok:
        FAILS.append(what)
        print(f"  FAIL  {what}")
    return ok


def issued_sat(height):
    """satoshis issued by the subsidy schedule through block `height`"""
    total, h, era = 0, height + 1, 0
    while h > 0 and (50 * qc.SAT >> era) > 0:
        n = min(h, 210_000)
        total += n * (50 * qc.SAT >> era)
        h -= n
        era += 1
    return total


def sat(btc):
    return int(round(float(btc) * 1e8))


def load_scans():
    with open(os.path.join(D, "weekly_scans.csv"), newline="") as f:
        return list(csv.DictReader(f))


def load_outputs():
    by = {}
    with gzip.open(os.path.join(D, "output_exposure_daily.csv.gz"), "rt", newline="") as f:
        for r in csv.DictReader(f):
            by.setdefault(int(r["height"]), {"date": r["date"], "source": r["source"], "rows": []})["rows"].append(
                ((r["cls"], r["exposed"] == "true"), int(r["n"]), int(r["sat"]), r["exposed"]))
    return by


def cube_files():
    return sorted((int(m.group(1)), os.path.join(D, n)) for n in os.listdir(D) if (m := re.fullmatch(r"cube_(\d+)\.csv", n)))


def refs_of(row):
    """a weekly scan row as the keyword arguments of cube.against_scan"""
    return dict(funded_sat=sat(row["supply_btc"]), exposed_sat=sat(row["exposed_btc"]),
                exposed_addrs=int(row["exposed_addresses"]),
                by_cause={k: sat(row[f"{k}_btc"]) for k in CAUSES},
                tiers={i + 1: (int(row[f"{k}_addresses"]), sat(row[f"{k}_btc"])) for i, k in enumerate(TIERS)},
                never_sat=sat(row["never_btc"]))


def check_sums():
    with open(os.path.join(D, "SHA256SUMS")) as f:
        want = dict(reversed(ln.split()) for ln in f if ln.strip())
    have = sorted(n for n in os.listdir(D) if n != "SHA256SUMS" and not n.startswith("."))
    check(sorted(want) == have, f"SHA256SUMS names {sorted(want)}, data/ holds {have}")
    for n in have:
        with open(os.path.join(D, n), "rb") as f:
            check(hashlib.sha256(f.read()).hexdigest() == want.get(n), f"sha256 of data/{n}")


def check_scans(scans):
    check(len(scans) >= 1, "weekly_scans.csv has rows")
    hs = [int(r["height"]) for r in scans]
    check(hs == sorted(set(hs)), "weekly scans: heights strictly rising")
    check([r["block_time_utc"] for r in scans] == sorted(r["block_time_utc"] for r in scans), "weekly scans: block times rising")
    for r in scans:
        h = int(r["height"])
        f = {k: float(v) for k, v in r.items() if k.endswith("_btc")}
        check(r["as_of_exact"] in ("true", "false"), f"scan {h}: as_of_exact")
        check(abs(sum(f[f"{k}_btc"] for k in CAUSES) - f["exposed_btc"]) <= BTC_TOL, f"scan {h}: the five causes sum to the exposed supply")
        check(abs(f["never_btc"] + f["inactive_btc"] + f["active_btc"] - f["exposed_btc"]) <= BTC_TOL, f"scan {h}: the activity tiers sum to the exposed supply")
        check(int(r["never_addresses"]) + int(r["inactive_addresses"]) + int(r["active_addresses"]) == int(r["exposed_addresses"]),
              f"scan {h}: the activity tiers' addresses sum to the exposed addresses")
        tb = [f[f"{k}_btc"] for k in TIERS]
        ta = [int(r[f"{k}_addresses"]) for k in TIERS]
        check(tb == sorted(tb, reverse=True) and ta == sorted(ta, reverse=True) and tb[0] <= f["exposed_btc"] + BTC_TOL
              and ta[0] <= int(r["exposed_addresses"]), f"scan {h}: the balance tiers nest")
        check(f["exposed_btc"] <= f["exposed_whole_balance_btc"] + BTC_TOL <= f["supply_btc"] + 2 * BTC_TOL,
              f"scan {h}: exposed <= whole-balance exposed <= supply")
        check(int(r["exposed_addresses_min_0001"]) <= int(r["exposed_addresses"]) <= int(r["addresses"]), f"scan {h}: address counts nest")
        over = f["supply_btc"] - issued_sat(h) / 1e8
        check(-25_000 <= over <= MULTISIG_SLACK_BTC,
              f"scan {h}: unspent supply is {over:+,.1f} BTC against issued supply (a dataset with missing blocks counts spent coins)")


def check_cubes(scans):
    by_h = {int(r["height"]): r for r in scans}
    cubes = cube_files()
    check(bool(cubes), "at least one data/cube_<height>.csv")
    out = {}
    for h, path in cubes:
        cells = scan.read_cube(path)
        out[h] = cells
        check(qc.problems(cells) == [], f"cube {h} is well formed: {qc.problems(cells)[:2]}")
        if not check(h in by_h, f"cube {h} has a weekly scan at its block"):
            continue
        bad = qc.against_scan(cells, tol_sat=2, **refs_of(by_h[h]))
        check(not bad, f"cube {h} re-adds to its scan: {bad[:2]}")
        # the cube splits inactive from active at the block's own time and a scan made as it happened at its run time, a
        # few minutes later: the two splits may differ by the addresses in between, never their sum
        exp = [c for c in cells if c["exposed"] and c["act"] >= 0]
        spent_btc = float(by_h[h]["inactive_btc"]) + float(by_h[h]["active_btc"])
        check(abs(sum(c["sat"] for c in exp) / 1e8 - spent_btc) <= BTC_TOL, f"cube {h}: exposed bitcoin on addresses that have spent equals its scan's")
        check(sum(c["addrs"] for c in exp) == int(by_h[h]["inactive_addresses"]) + int(by_h[h]["active_addresses"]),
              f"cube {h}: exposed addresses that have spent equal its scan's")
        drift = abs(sum(c["sat"] for c in exp if c["act"] >= 1) / 1e8 - float(by_h[h]["inactive_btc"]))
        check(drift <= 0.0001 * float(by_h[h]["exposed_btc"]), f"cube {h}: its inactive tier is within 0.01% of the exposed supply of its scan's ({drift:.2f} BTC)")
        # the scan's address count also holds addresses whose only outputs carry no value; the cube counts holders of value
        check(sum(c["addrs"] for c in cells) <= int(by_h[h]["addresses"]), f"cube {h}: no more addresses than its scan counts")
    return out


def check_outputs(outs, scans):
    by_h = {int(r["height"]): r for r in scans}
    hs = sorted(outs)
    check(hs[0] == 0, "the output series starts at the genesis block")
    g = {k: (n, s) for k, n, s, _e in outs[0]["rows"]}
    check(g.get(("p2pk", True)) == (1, 50 * qc.SAT) and sum(n for n, _s in g.values()) == 1, "block 0: one P2PK output of 50 BTC")
    dates = [outs[h]["date"] for h in hs]
    check(dates == sorted(dates) and len(set(dates)) >= len(dates) - sum(1 for h in hs if outs[h]["source"] == "scan"),
          "the output series: dates rise, one block a day (a scan may share its day)")
    states = list(history.STATES)
    shared = 0
    for h in hs:
        rows = outs[h]["rows"]
        check([k for k, _n, _s, _e in rows] == states, f"outputs at {h}: exactly the eight states, in order")
        check(all(n >= 0 and s >= 0 for _k, n, s, _e in rows), f"outputs at {h}: nothing negative")
        check(sum(s for _k, _n, s, _e in rows) <= issued_sat(h), f"outputs at {h}: no more value than issued")
        if h in by_h:
            shared += 1
            lv = {k: (n, s) for k, n, s, _e in rows}
            r = by_h[h]
            for c in ("p2pk", "p2tr", "keyhash", "scripthash"):
                check(abs(lv[(c, True)][1] / 1e8 - float(r[f"{c}_btc"])) <= BTC_TOL, f"outputs at {h}: exposed {c} equals the weekly scan's")
            rest = sum(s for (c, _e), (_n, s) in lv.items() if c != "multisig") / 1e8 - (float(r["supply_btc"]) - float(r["multisig_btc"]))
            check(abs(rest) <= BTC_TOL, f"outputs at {h}: supply outside bare multisig equals the weekly scan's ({rest:+.6f} BTC)")
    check(shared >= 2, f"the output series meets the weekly scans at {shared} blocks (a rebuilt history and a scan's own rows)")
    return shared


def check_cube_outputs(cubes, outs):
    fold = {"p2pk": "p2pk", "p2tr": "p2tr", "multisig": "multisig", "p2pkh": "keyhash", "p2wpkh": "keyhash",
            "p2sh": "scripthash", "p2wsh": "scripthash", "other": "other"}
    for h, cells in cubes.items():
        if not check(h in outs, f"cube {h}: the output series has its block"):
            continue
        lv = {k: (n, s) for k, n, s, _e in outs[h]["rows"]}
        got = {}
        for c in cells:
            k = (fold[c["stype"]], c["exposed"])
            got[k] = (got.get(k, (0, 0))[0] + c["n"], got.get(k, (0, 0))[1] + c["sat"])
        for k in history.STATES:
            n, s = got.get(k, (0, 0))
            check(n == lv[k][0], f"cube {h}: outputs of {k} equal the output series ({n:,} / {lv[k][0]:,})")
            if k[0] != "multisig":             # the cube's bare-multisig value is attributed to each key; the series counts it once
                check(s == lv[k][1], f"cube {h}: value of {k} equals the output series")
            else:
                check(s >= lv[k][1], f"cube {h}: bare-multisig value attributed to each key is no less than counted once")


def check_model():
    with open(os.path.join(D, "input_sizes_978754.json")) as f:
        m = json.load(f)
    want = {"p2pkh": m["by_type"]["pubkeyhash"]["mean"], "p2sh": m["by_type"]["scripthash"]["mean"],
            "p2wpkh": m["by_type"]["witness_v0_keyhash"]["mean"], "p2wsh": m["by_type"]["witness_v0_scripthash"]["mean"],
            "p2tr": m["by_kind"]["P2TR key path"]["mean"]}
    for k, v in want.items():
        check(abs(qc.IN_VB[k] - round(v, 2)) < 1e-9, f"cube.IN_VB[{k}] = {qc.IN_VB[k]} is the measured mean {v:.4f}")
    check(abs(qc.TX_OVERHEAD_VB - round(m["tx_overhead_vb"]["median"], 1)) < 1e-9, "the transaction overhead is the measured median")
    check(m["inputs"] == sum(s["n"] for s in m["by_type"].values()) == 381_782 and len(m["heights"]) == 48,
          "the measurement is 381,782 inputs over 48 blocks")
    check(qc.SHELL_VB == qc.TX_OVERHEAD_VB + qc.OUT_VB, "the shell is the overhead plus one output")


def check_explorer(cubes):
    import build_explorer
    h = max(cubes)
    when = ""
    for r in load_scans():
        if int(r["height"]) == h:
            when = r["block_time_utc"].replace("T", " ").replace("Z", "")[:16]
    want = build_explorer.page(cubes[h], h, when)
    with open(os.path.join(ROOT, "explorer", "index.html"), encoding="utf-8") as f:
        check(f.read() == want, f"explorer/index.html is tools/build_explorer.py's page for the cube at {h}")


def figures(scans, cubes, outs):
    """the figures the README quotes, each exactly as printed there"""
    last, first = scans[-1], scans[0]
    h = int(last["height"])
    cells = cubes[h]
    k, k1 = qc.kpis(cells), qc.kpis(cells, min_band=1)
    f = {x: float(v) for x, v in last.items() if x.endswith("_btc")}
    lv = {key: (n, s) for key, n, s, _e in outs[h]["rows"]}
    n_all = sum(n for n, _s in lv.values())
    n_exp = sum(n for (c, e), (n, _s) in lv.items() if e)
    peak = max(scans, key=lambda r: float(r["exposed_btc"]))
    return {
        "block": f"{h:,}",
        "block time": last["block_time_utc"].replace("T", " ")[:16] + " UTC",
        "scans": f"{len(scans)} scans",
        "first block": f"{int(first['height']):,}",
        "supply": f"{f['supply_btc']:,.0f} BTC",
        "exposed": f"{f['exposed_btc']:,.0f} BTC",
        "exposed share": f"{f['exposed_btc'] / f['supply_btc'] * 100:.1f}%",
        "exposed whole": f"{f['exposed_whole_balance_btc']:,.0f} BTC",
        "whole minus headline": f"differ by {f['exposed_whole_balance_btc'] - f['exposed_btc']:,.0f} BTC",
        "exposed addresses": f"{int(last['exposed_addresses']):,}",
        "exposed addresses above dust": f"{int(last['exposed_addresses_min_0001']):,}",
        "p2pk": f"{f['p2pk_btc']:,.0f} BTC", "p2tr": f"{f['p2tr_btc']:,.0f} BTC", "multisig": f"{f['multisig_btc']:,.0f} BTC",
        "keyhash": f"{f['keyhash_btc']:,.0f} BTC", "scripthash": f"{f['scripthash_btc']:,.0f} BTC",
        "never": f"{f['never_btc']:,.0f} BTC", "inactive": f"{f['inactive_btc']:,.0f} BTC", "active": f"{f['active_btc']:,.0f} BTC",
        "ge1 addresses": f"{int(last['ge1_addresses']):,}", "ge1 btc": f"{f['ge1_btc']:,.0f} BTC",
        "ge1 share": f"{f['ge1_btc'] / f['exposed_btc'] * 100:.1f}%",
        "outputs": f"{n_all:,}", "outputs exposed": f"{n_exp:,}", "outputs exposed share": f"{n_exp / n_all * 100:.1f}%",
        "cube cells": f"{len(cells)} cells",
        "blocks all exposed": f"{k['migrate_blocks']:,.0f} full blocks", "days all exposed": f"{k['migrate_days']:,.1f} days",
        "blocks ge1": f"{k1['migrate_blocks']:,.0f} full blocks", "days ge1": f"{k1['migrate_days']:,.1f} days",
        "peak": f"{float(peak['exposed_btc']):,.0f} BTC", "peak block": f"{int(peak['height']):,}",
        "series days": f"{len(outs) - sum(1 for v in outs.values() if v['source'] == 'scan'):,} days",
        "series rows": f"{sum(len(v['rows']) for v in outs.values()):,} rows",
    }


def check_readme(figs):
    with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as f:
        text = f.read()
    for name, s in figs.items():
        check(s in text, f"README quotes {name} as {s!r}")


def check_tests():
    skipped = False
    for t in ("test_cube.py", "test_view.py", "test_history.py"):
        p = subprocess.run([sys.executable, "-B", os.path.join(ROOT, "tests", t)], capture_output=True, text=True, timeout=600)
        tail = p.stderr.strip().splitlines()[-1] if p.stderr.strip() else ""
        check(p.returncode == 0 and tail.startswith("OK"), f"tests/{t}: {tail or p.stderr[-200:]}")
        skipped = skipped or "skipped" in tail
    return skipped


def main():
    scans = load_scans()
    outs = load_outputs()
    check_sums()
    check_scans(scans)
    cubes = check_cubes(scans)
    shared = check_outputs(outs, scans)
    check_cube_outputs(cubes, outs)
    check_model()
    check_explorer(cubes)
    figs = figures(scans, cubes, outs)
    check_readme(figs)
    skipped = check_tests()
    if "--figures" in sys.argv:
        for k, v in figs.items():
            print(f"  {k:30s} {v}")
    print(f"{CHECKS[0]:,} checks; {len(scans)} weekly scans, {len(cubes)} cube(s), {len(outs):,} blocks of the output series "
          f"({shared} shared with a scan)")
    if skipped:
        print("NOTE: node is not installed, so the explorer's script twin was NOT run against its Python twin")
    if FAILS:
        print(f"FAIL: {len(FAILS)} check(s) failed")
        return 1
    print("PASS: every check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
