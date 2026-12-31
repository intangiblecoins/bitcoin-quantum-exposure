#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Unspent outputs by key exposure at the end of every UTC day since 2009.

The scan (scan.py) measures the unspent set at one block. This counts the OUTPUTS at every past block, from the
same public dataset and on the scan's own definition:
  * the key is in the output (P2PK, Taproot, bare multisig): exposed from the block that created it;
  * key hash / script hash (P2PKH, P2WPKH, P2SH, P2WSH): exposed from the first block in which the address holding
    it has been spent from, and never before the output exists;
  * anything else (nonstandard, unknown witness programs, no address): not exposed.
Outputs that hold no value and OP_RETURN outputs are not counted. A bare-multisig output counts once (the scan's
bitcoin figures attribute it to each of its keys).

ONE paid statement (`build`, about 1 TiB, a little over $6 at the on-demand rate) writes a small table of changes
per block, class and state in YOUR project; every level is then a running sum of it (a few MB a read). An output's
life: created at c, spent at s, key visible from e = c (by type) or max(c, the address's first spend). At the END
of block h it is in the set when c <= h < s, and exposed when e <= h.

    python3 -m quantum_exposure.history --project P --dataset D scope      # the as-of block and the dry-run cost
    python3 -m quantum_exposure.history --project P --dataset D build      # the one paid step
    python3 -m quantum_exposure.history --project P --dataset D levels --out out/output_exposure_daily.csv
    python3 -m quantum_exposure.history --project P --dataset D check --scan out/scan_981866.json
    python3 -m quantum_exposure.history --project P --dataset D selftest   # the SQL against the definition, + mutants

`check` compares the levels at a scan's own block with that scan (scan.py's JSON): the exposed bitcoin of P2PK,
Taproot, reused key hash and reused script hash, the supply outside bare multisig, and the output counts by state.
`selftest` builds a twenty-output chain as tables in your dataset, applies the definition output by output in
Python, requires the SQL to agree at every block, and then requires eleven wrong versions of the SQL to disagree.
"""
import argparse
import csv
import datetime as dt
import gzip
import json
import os
import sys

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from quantum_exposure import scan as qs  # noqa: E402

T_EV = None
# class of an output: the scan's five causes + other; and which (class, exposed) states exist
CLS_SQL = ("CASE o.type WHEN 'pubkey' THEN 'p2pk' WHEN 'witness_v1_taproot' THEN 'p2tr' WHEN 'multisig' THEN 'multisig' "
           "WHEN 'pubkeyhash' THEN 'keyhash' WHEN 'witness_v0_keyhash' THEN 'keyhash' "
           "WHEN 'scripthash' THEN 'scripthash' WHEN 'witness_v0_scripthash' THEN 'scripthash' ELSE 'other' END")
STATES = qs.OUT_STATES
CLS_OF_TYPE = {"pubkey": "p2pk", "witness_v1_taproot": "p2tr", "multisig": "multisig", "pubkeyhash": "keyhash",
               "witness_v0_keyhash": "keyhash", "scripthash": "scripthash", "witness_v0_scripthash": "scripthash"}
BTC_TOL = 1e-4          # a scan's figures are doubles; the levels are exact satoshi sums


def need(cond, why):
    if not cond:
        raise SystemExit(f"need: {why}")


def configure(project, dataset):
    global T_EV
    qs.configure(project, dataset)
    T_EV = f"{project}.{dataset}.qx_events"


def sql_events(h):
    """the change in the number and value of unspent outputs per block, class and state, for every block <= h"""
    h = int(h)
    return f"""
      CREATE OR REPLACE TABLE `{T_EV}` AS
      WITH fs AS (
        SELECT a AS addr, MIN(block_number) AS f_h
        FROM {qs.INPUTS}, UNNEST(addresses) a WHERE block_number <= {h} GROUP BY a),
      o AS (
        SELECT {CLS_SQL} AS cls, o.value AS value, o.block_number AS c_h, i.block_number AS s_h,
               o.addresses[SAFE_OFFSET(0)] AS addr
        FROM {qs.OUTPUTS} o
        LEFT JOIN (SELECT spent_transaction_hash, spent_output_index, block_number FROM {qs.INPUTS} WHERE block_number <= {h}) i
          ON o.transaction_hash = i.spent_transaction_hash AND o.index = i.spent_output_index
        WHERE o.block_number <= {h} AND COALESCE(o.type, '') != 'nulldata' AND o.value > 0),
      j AS (
        SELECT o.cls, o.value, o.c_h, o.s_h,
               CASE WHEN o.cls IN ('p2pk', 'p2tr', 'multisig') THEN o.c_h
                    WHEN o.cls IN ('keyhash', 'scripthash') THEN GREATEST(o.c_h, fs.f_h) END AS e_h
        FROM o LEFT JOIN fs ON fs.addr = o.addr
        WHERE o.s_h IS NULL OR o.s_h > o.c_h)
      SELECT h, cls, exposed, SUM(dn) AS dn, SUM(dsat) AS dsat FROM (
        SELECT c_h AS h, cls, IFNULL(e_h = c_h, FALSE) AS exposed, 1 AS dn, value AS dsat FROM j
        UNION ALL
        SELECT e_h, cls, FALSE, -1, -value FROM j WHERE e_h > c_h AND (s_h IS NULL OR s_h > e_h)
        UNION ALL
        SELECT e_h, cls, TRUE, 1, value FROM j WHERE e_h > c_h AND (s_h IS NULL OR s_h > e_h)
        UNION ALL
        SELECT s_h, cls, IFNULL(e_h < s_h, FALSE), -1, -value FROM j WHERE s_h IS NOT NULL)
      GROUP BY h, cls, exposed"""


def sql_levels(hs):
    """levels at each of the sorted heights hs: k = the first height that sees a change, then a running sum over k"""
    arr = "[" + ",".join(str(int(h)) for h in hs) + "]"
    return f"""
      WITH b AS (SELECT RANGE_BUCKET(h - 1, {arr}) AS k, cls, exposed, SUM(dn) AS dn, SUM(dsat) AS dsat
                 FROM `{T_EV}` WHERE h <= {int(hs[-1])} GROUP BY 1, 2, 3)
      SELECT k, cls, exposed, SUM(dn) OVER w AS n, SUM(dsat) OVER w AS sat
      FROM b WINDOW w AS (PARTITION BY cls, exposed ORDER BY k)"""


def levels(hs):
    """{height: {(cls, exposed): (n, sat)}} for every height in hs, dense over STATES (a state with no change yet
    is 0)"""
    got = {}
    for r in qs.rows(sql_levels(hs)):
        got[(int(r["k"]), r["cls"], bool(r["exposed"]))] = (int(r["n"]), int(r["sat"]))
    extra = {(c, e) for _k, c, e in got} - set(STATES)
    need(not extra, f"a (class, state) the definition does not allow: {sorted(extra)}")
    out, run = {}, {s: (0, 0) for s in STATES}
    for k, h in enumerate(hs):
        for s in STATES:
            run[s] = got.get((k, s[0], s[1]), run[s])
        out[h] = dict(run)
    return out


def past_asof(h):
    """the highest block of a change row beyond the as-of block h, or None: the table must be the chain as of h and
    no more"""
    top = qs.rows(f"SELECT MAX(h) AS top FROM `{T_EV}`")[0]["top"]
    return int(top) if top is not None and int(top) > int(h) else None


def built_height():
    try:
        d = qs.bq().get_table(T_EV).description or ""
    except Exception:
        return None
    n = d[len(qs.AS_OF_LABEL):]
    return int(n) if d.startswith(qs.AS_OF_LABEL) and n.isdigit() else None


def day_ends(blocks, h):
    """[(date, height, block_time)]: for each UTC day with a block, the highest block whose time is before the next
    midnight, over blocks <= h. `blocks` = [(height, aware datetime)]. A running maximum over block time, so the
    heights never step back (block times do)"""
    out, top, top_ts = {}, -1, None
    for height, ts in sorted(((hh, ts.astimezone(dt.timezone.utc)) for hh, ts in blocks if hh <= h), key=lambda x: (x[1], x[0])):
        if height > top:
            top, top_ts = height, ts
        out[ts.date()] = (top, top_ts)
    ends, seen = [], set()
    for d in sorted(out):
        hh, ts = out[d]
        if hh not in seen:              # a day whose blocks all carry an earlier day's later heights adds nothing
            seen.add(hh)
            ends.append((d, hh, ts))
    return ends


def dataset_blocks(h):
    return [(int(r["number"]), r["timestamp"]) for r in
            qs.rows(f"SELECT number, timestamp FROM {qs.BLOCKS} WHERE number <= {int(h)}")]


def _whole(h=None):
    st = qs.bq_state()
    print(f"dataset tip {st['max_height']:,}; missing heights {st['missing_blocks']}; duplicate heights "
          f"{st['dup_blocks']}; last-{qs.RECENT_WINDOW_DAYS}-day transaction-count gaps {st['tx_gap_blocks']}")
    need(not (st["missing_blocks"] or st["dup_blocks"] or st["tx_gap_blocks"]), "the dataset is not whole")
    need(h is None or st["max_height"] >= h, f"the dataset's tip is below block {h}")
    return st


def cmd_scope(a):
    st = _whole(a.height)
    h = a.height or st["max_height"]
    est = qs.dry_bytes(sql_events(h).replace(f"CREATE OR REPLACE TABLE `{T_EV}` AS", ""))
    print(f"as-of block {h:,}. build, dry run: {est / 2**40:.2f} TiB, about ${qs.usd(est):.2f} at "
          f"${qs.USD_PER_TIB}/TiB, one statement, one time. Nothing was built")


def cmd_build(a):
    st = _whole(a.height)
    h = a.height or st["max_height"]
    q = sql_events(h)
    est = qs.dry_bytes(q.replace(f"CREATE OR REPLACE TABLE `{T_EV}` AS", ""))
    print(f"[build] as of block {h:,}; dry run {est / 2**40:.2f} TiB, about ${qs.usd(est):.2f}", flush=True)
    b = qs.run(q)
    qs._label(T_EV, f"{qs.AS_OF_LABEL}{h}", a.expire_days or None)
    n = qs.rows(f"SELECT COUNT(*) AS n FROM `{T_EV}`")[0]["n"]
    print(f"[build] scanned {b / 2**40:.2f} TiB, about ${qs.usd(b):.2f}; {n:,} change rows in {T_EV}", flush=True)


COLS = ("date", "height", "block_time_utc", "cls", "exposed", "n", "sat", "source")


def cmd_levels(a):
    h = built_height()
    need(h is not None, "no change table: run `build` first")
    need(past_asof(h) is None, f"change rows past the as-of block {h}")
    ends = day_ends(dataset_blocks(h), h)
    need(ends[-1][1] == h, f"the last day's block {ends[-1][1]} is not the as-of block {h}")
    L = levels([e[1] for e in ends])
    neg = [(hh, s) for hh in L for s, v in L[hh].items() if v[0] < 0 or v[1] < 0]
    need(not neg, f"{len(neg)} negative levels, first {neg[0] if neg else None}")
    op = gzip.open if a.out.endswith(".gz") else open
    with op(a.out, "wt", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(COLS)
        for d, hh, ts in ends:
            for c, e in STATES:
                w.writerow([d.isoformat(), hh, ts.strftime("%Y-%m-%dT%H:%M:%SZ"), c, "true" if e else "false",
                            L[hh][(c, e)][0], L[hh][(c, e)][1], "history"])
    print(f"wrote {len(ends) * len(STATES):,} rows, {len(ends):,} days {ends[0][0]} to {ends[-1][0]}, to {a.out}")


def against_scan(level, scan):
    """how the levels at a scan's block differ from the scan (scan.py's JSON document): [] = they agree. The scan's
    bitcoin by cause, its supply outside bare multisig, and (when the scan carries them) its output counts"""
    bad = []
    cause = {b["key"]: float(b["btc"]) for b in scan["breakdown"] if b["dimension"] == "cause"}
    for c in ("p2pk", "p2tr", "keyhash", "scripthash"):
        d = level[(c, True)][1] / 1e8 - cause[c]
        if abs(d) > BTC_TOL:
            bad.append(f"exposed {c}: {d:+.6f} BTC from the scan")
    rest = sum(v[1] for s, v in level.items() if s[0] != "multisig") / 1e8 - (float(scan["summary"]["funded_btc"]) - cause["multisig"])
    if abs(rest) > BTC_TOL:
        bad.append(f"supply outside bare multisig: {rest:+.6f} BTC from the scan")
    for o in scan.get("outputs") or []:
        got = level[(o["cls"], bool(o["exposed"]))]
        if got != (int(o["n"]), int(o["sat"])):
            bad.append(f"outputs {o['cls']} exposed={o['exposed']}: {got} against the scan's {(o['n'], o['sat'])}")
    return bad


def cmd_check(a):
    h = built_height()
    need(h is not None, "no change table: run `build` first")
    scans = [json.load(open(p)) for p in a.scan]
    need(all(s["height"] <= h for s in scans), f"a scan is above the change table's block {h}")
    hs = sorted({s["height"] for s in scans})
    L = levels(hs)
    bad = []
    for s in scans:
        b = against_scan(L[s["height"]], s)
        print(f"scan at block {s['height']:,}: {'equal' if not b else '; '.join(b)}")
        bad += b
    need(not bad, "the levels differ from a scan")


# ── selftest: the change-per-block SQL against the DEFINITION applied output by output ───────────────────────────
# (txid, index, type, value, addresses, created) and (spent txid, spent index, block, spending tx, addresses)
SYN_OUT = [("a", 0, "pubkeyhash", 10, ["A1"], 2), ("b", 0, "pubkeyhash", 20, ["A1"], 3), ("c", 0, "pubkeyhash", 5, ["A1"], 7),
           ("d", 0, "witness_v0_keyhash", 30, ["A2"], 4), ("e", 0, "pubkey", 50, ["A3"], 1), ("f", 0, "witness_v1_taproot", 7, ["A4"], 5),
           ("g", 0, "multisig", 9, ["M1", "M2"], 5), ("h", 0, "nonstandard", 3, [], 2), ("i", 0, "nulldata", 1, [], 2),
           ("j", 0, "scripthash", 11, ["S1"], 3), ("k", 0, "scripthash", 13, ["S1"], 3), ("l", 0, "pubkeyhash", 0, ["A1"], 6),
           ("m", 0, "witness_v0_scripthash", 17, ["S2"], 6), ("n", 0, "pubkeyhash", 4, ["A5"], 8), ("p", 0, "pubkey", 6, ["A3"], 9),
           ("q", 0, "witness_v0_keyhash", 8, ["A2"], 9), ("r", 0, "pubkeyhash", 2, ["A6"], 4), ("s", 0, "pubkeyhash", 3, ["A6"], 5)]
SYN_IN = [("a", 0, 5, "s1", ["A1"]),        # A1's first spend, block 5: b flips to exposed, c is born exposed
          ("j", 0, 6, "s2", ["S1"]),        # S1's first spend spends j itself (never exposed); k flips
          ("k", 0, 8, "s3", ["S1"]), ("n", 0, 8, "s4", ["A5"]),      # n created and spent in block 8: never in a block-end set
          ("e", 0, 9, "s5", ["A3"]), ("d", 0, 10, "s6", ["A2"]),     # A2 first spends at 10: q flips then
          ("f", 0, 12, "s7", ["A4"]),       # beyond the as-of block 11: must not be seen
          ("r", 0, 12, "s8", ["A6"])]       # A6's FIRST spend is beyond it too: r and s stay unexposed
SYN_H = 11
ALWAYS, HASHED = ("p2pk", "p2tr", "multisig"), ("keyhash", "scripthash")


def oracle(h):
    """the definition, output by output, at the end of block h"""
    spent = {(t, i): b for t, i, b, _x, _a in SYN_IN if b <= SYN_H}
    first = {}
    for _t, _i, b, _x, addrs in SYN_IN:
        if b <= SYN_H:
            for ad in addrs:
                first[ad] = min(first.get(ad, b), b)
    out = {s: [0, 0] for s in STATES}
    for t, i, typ, v, addrs, c in SYN_OUT:
        if typ == "nulldata" or v <= 0 or c > h or spent.get((t, i), 10**9) <= h:
            continue
        cl = CLS_OF_TYPE.get(typ, "other")
        exp = cl in ALWAYS or (cl in HASHED and bool(addrs) and first.get(addrs[0], 10**9) <= h)
        out[(cl, exp)][0] += 1
        out[(cl, exp)][1] += v
    return {s: tuple(v) for s, v in out.items()}


def _syn_tables():
    o = ",\n".join(f"STRUCT('{t}' AS transaction_hash, {i} AS index, '{typ}' AS type, NUMERIC '{v}' AS value, "
                   f"{'ARRAY<STRING>' if not ad else ''}{json.dumps(ad)} AS addresses, {c} AS block_number, "
                   f"TIMESTAMP_ADD(TIMESTAMP '2020-01-01 00:00:00+00', INTERVAL {c} DAY) AS block_timestamp)"
                   for t, i, typ, v, ad, c in SYN_OUT)
    n = ",\n".join(f"STRUCT('{t}' AS spent_transaction_hash, {i} AS spent_output_index, {b} AS block_number, "
                   f"'{x}' AS transaction_hash, {json.dumps(ad)} AS addresses, "
                   f"TIMESTAMP_ADD(TIMESTAMP '2020-01-01 00:00:00+00', INTERVAL {b} DAY) AS block_timestamp)" for t, i, b, x, ad in SYN_IN)
    qs.run(f"CREATE OR REPLACE TABLE {qs.OUTPUTS} AS SELECT * FROM UNNEST([{o}])")
    qs.run(f"CREATE OR REPLACE TABLE {qs.INPUTS} AS SELECT * FROM UNNEST([{n}])")


def _syn_check(mutate=None):
    q = sql_events(SYN_H)
    if mutate:
        q2 = mutate(q)
        assert q2 != q, "a mutant that changes nothing"
        q = q2
    qs.run(q)
    hs = list(range(1, SYN_H + 1))
    L = levels(hs)
    bad = [f"block {h}: sql {sorted(L[h].items())} != definition {sorted(oracle(h).items())}" for h in hs if L[h] != oracle(h)]
    # a level never reads a change past its block, so an unbounded build gives the same levels: the bound is pinned here
    top = past_asof(SYN_H)
    return bad + ([f"change rows past the as-of block {SYN_H}: up to block {top}"] if top else [])


END_STATE = {("keyhash", True): (3, 33), ("keyhash", False): (2, 5), ("multisig", True): (1, 9), ("other", False): (1, 3),
             ("p2tr", True): (1, 7), ("p2pk", True): (1, 6), ("scripthash", False): (1, 17), ("scripthash", True): (0, 0)}


def cmd_selftest(a):
    global T_EV
    ds = f"{qs.PROJECT}.{qs.DATASET}"
    saved = (qs.OUTPUTS, qs.INPUTS, T_EV, qs.QR_UTXO, qs.QR_IN, qs.JOIN)
    try:
        need(oracle(SYN_H) == END_STATE, f"the oracle itself is off the hand-computed end state: {oracle(SYN_H)}")
        qs.OUTPUTS, qs.INPUTS, T_EV = f"`{ds}.qxt_outputs`", f"`{ds}.qxt_inputs`", f"{ds}.qxt_events"
        _syn_tables()
        bad = _syn_check()
        print("selftest:", f"PASS (levels at blocks 1..{SYN_H} equal the definition applied output by output)" if not bad else bad)
        need(not bad, "the change-per-block SQL is wrong")
        muts = {
            "an address's first spend ignored (hashed outputs never flip)": lambda q: q.replace("GREATEST(o.c_h, fs.f_h)", "CAST(NULL AS INT64)"),
            "exposed from creation whatever the first spend": lambda q: q.replace("GREATEST(o.c_h, fs.f_h)", "o.c_h"),
            "exposed from the first spend, even before the output exists": lambda q: q.replace("GREATEST(o.c_h, fs.f_h)", "fs.f_h"),
            "the flip row dropped": lambda q: q.replace("SELECT e_h, cls, TRUE, 1, value FROM j WHERE e_h > c_h AND (s_h IS NULL OR s_h > e_h)",
                                                        "SELECT e_h, cls, TRUE, 1, value FROM j WHERE FALSE"),
            "an output spent in its address's first-spend block leaves as exposed": lambda q: q.replace("IFNULL(e_h < s_h, FALSE)", "IFNULL(e_h <= s_h, FALSE)"),
            "spends unbounded": lambda q: q.replace(f"FROM {qs.INPUTS} WHERE block_number <= {SYN_H}) i", f"FROM {qs.INPUTS}) i"),
            "first spends unbounded": lambda q: q.replace(f"UNNEST(addresses) a WHERE block_number <= {SYN_H} GROUP BY a", "UNNEST(addresses) a GROUP BY a"),
            "zero-value outputs counted": lambda q: q.replace(" AND o.value > 0", ""),
            "OP_RETURN outputs counted": lambda q: q.replace(" AND COALESCE(o.type, '') != 'nulldata'", ""),
            "same-block create and spend counted": lambda q: q.replace("WHERE o.s_h IS NULL OR o.s_h > o.c_h", "WHERE TRUE"),
            "Taproot not exposed by type": lambda q: q.replace("('p2pk', 'p2tr', 'multisig')", "('p2pk', 'multisig')"),
        }
        for name, m in muts.items():
            try:
                caught = bool(_syn_check(m))
            except SystemExit as e:              # levels() refused a state the definition does not allow: caught too
                caught = "does not allow" in str(e)
            print(f"  mutant ({name}): {'caught' if caught else 'ESCAPED'}")
            need(caught, f"mutant escaped: {name}")
        print(f"  {len(muts)} mutants, 0 escaped")
        # the SCAN's output counts on the same chain: the two SQL paths and the definition must agree at the as-of block
        qs.QR_UTXO, qs.QR_IN = f"{ds}.qxt_utxo", f"{ds}.qxt_in"
        qs.JOIN = f"`{qs.QR_UTXO}` u LEFT JOIN `{qs.QR_IN}` i USING(addr)"
        want = oracle(SYN_H)

        def scan_outputs(mut=None):
            q = qs.build_utxo_sql(SYN_H)
            if mut:
                q2 = mut(q)
                assert q2 != q, "a mutant that changes nothing"
                q = q2
            qs.run(q)
            qs.run(qs.build_inputs_sql(SYN_H))
            funded = qs.rows(f"SELECT SUM(bal_sat) / 1e8 AS f FROM `{qs.QR_UTXO}`")[0]["f"]
            return qs.analyze_outputs({"funded_btc": float(funded)})

        got, note = scan_outputs()
        need(got == want, f"the scan's output counts: {sorted(got.items())} != {sorted(want.items())} ({note})")
        print(f"  the scan: its output counts equal the definition at block {SYN_H} ({note})")
        wm = {"a bare-multisig output counted once per key": lambda q: q.replace(qs.ONE, "(o.value > 0)"),
              "zero-value outputs counted": lambda q: q.replace(qs.ONE, "(COALESCE(slot, 0) = 0)"),
              "spends unbounded": lambda q: q.replace(f"FROM {qs.INPUTS} WHERE block_number <= {SYN_H}) i", f"FROM {qs.INPUTS}) i"),
              "Taproot outputs not counted as Taproot": lambda q: q.replace("AND o.type='witness_v1_taproot') AS n_p2tr", "AND FALSE) AS n_p2tr")}
        for name, m in wm.items():
            got, note = scan_outputs(m)
            print(f"  scan mutant ({name}): {'caught' if got != want else 'ESCAPED'}")
            need(got != want, f"scan mutant escaped: {name}")
        scan_outputs()
        funded = sum(v[1] for v in want.values()) + 9          # the two-key bare-multisig output's 9 sat, attributed twice
        total = sum(v[0] for v in want.values())
        need(qs.analyze_outputs({"funded_btc": funded / 1e8 + 1})[0] == {}, "output counts given for a scan they do not re-add to")
        need(qs.analyze_outputs({"funded_btc": funded / 1e8}, prev_total=total * 2)[0] == {}, "output counts given far from the last known level")
        need(qs.analyze_outputs({"funded_btc": funded / 1e8}, prev_total=total)[0] == want, "output counts refused at the last known level")
        print("  the scan's refusals: totals that do not re-add, and a count more than 15% from the last known level")
    finally:
        qs.OUTPUTS, qs.INPUTS, T_EV, qs.QR_UTXO, qs.QR_IN, qs.JOIN = saved


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--project", required=True, help="your Google Cloud project (it is billed for the queries)")
    ap.add_argument("--dataset", required=True, help="a dataset of yours for the scratch tables (it must exist)")
    ap.add_argument("cmd", choices=["scope", "build", "levels", "check", "selftest"])
    ap.add_argument("--height", type=int, help="the as-of block (default: the dataset's tip)")
    ap.add_argument("--out", default="output_exposure_daily.csv.gz", help="levels: the file to write")
    ap.add_argument("--scan", action="append", default=[], help="check: a scan_<height>.json written by scan.py (repeatable)")
    ap.add_argument("--expire-days", type=int, default=7, help="expire the change table after this many days (0 = never)")
    a = ap.parse_args(argv)
    configure(a.project, a.dataset)
    {"scope": cmd_scope, "build": cmd_build, "levels": cmd_levels, "check": cmd_check, "selftest": cmd_selftest}[a.cmd](a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
