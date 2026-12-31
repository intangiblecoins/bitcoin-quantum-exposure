#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""The scan: key exposure of the Bitcoin unspent set as of one block, from BigQuery's public dataset.

A funded address is KEY-EXPOSED when its public key is on chain:
  * the key is in the output itself: P2PK, P2TR, bare multisig. Exposed whatever the address has done;
  * the key is shown when the address spends: P2PKH / P2WPKH (key hash) and P2SH / P2WSH (script hash). Exposed
    once the address has been a spending input at least once.

For the unspent set as of the dataset's newest block it computes
  - the headline (exposed bitcoin and addresses), counted two ways: only the outputs behind a visible key, and the
    WHOLE balance of every exposed address (the two differ by hashed-type coins on addresses whose key shows in
    another output type);
  - an address count above a dust floor (bare-multisig key slots and dust triple the raw count on little value);
  - exposed bitcoin by cause (P2PK, Taproot, bare multisig, reused key hash, reused script hash);
  - spend-activity tiers and balance tiers of the exposed bitcoin;
  - unspent OUTPUTS by class and key exposure;
  - the cube (cube.py): script type x key exposed x balance band x years since the address last spent.

Method: two scratch tables in YOUR BigQuery project (per-address balances by type; per-address spend count and
last spend), then seven aggregations of their join. Measured at block 981,866: the two builds scan 1.24 TiB and
the aggregations 0.48 TiB, about $10.75 in all at the on-demand rate of $6.25 per TiB. `--dry-run` prints the
builds' estimate and runs nothing. You pay for what you run.

    python3 -m quantum_exposure.scan --project MY_PROJECT --dataset scratch --dry-run
    python3 -m quantum_exposure.scan --project MY_PROJECT --dataset scratch --out out/
    python3 -m quantum_exposure.scan --project MY_PROJECT --dataset scratch --out out/ --skip-build

GUARDS. The public dataset is not always whole: from July to mid-September 2026 it was missing 2,119 blocks, and a
missing block's INPUTS make the coins it spent look unspent, so a scan in that window counted more unspent supply
than had ever been issued. A scan is therefore refused (exit 2, nothing written) unless
  1. the dataset's `blocks` table holds every height from 0 to its tip exactly once;
  2. every block of the last RECENT_WINDOW_DAYS carries exactly `transaction_count` rows in `transactions`;
  3. (when you pass `--node-total-btc` and `--node-height`, from `bitcoin-cli gettxoutsetinfo`) the unspent supply
     is not above your node's UTXO-set total by more than FUNDED_TOLERANCE_BTC.
Checks 1 and 2 run BEFORE the paid build, so a holed dataset costs nothing.

AS OF ONE BLOCK. Both builds are bounded to the tip read by the guards: an output counts when it was created at
or before h and no input at or before h spends it. The scratch tables carry that height in their description, so
`--skip-build` describes the block they were built for, not the tip at a later moment. "Now" for the activity
tiers is that block's own time, so a scan is a function of its block alone.

DENOMINATOR. The unspent supply is the WHOLE unspent set less OP_RETURN. Outputs with an empty `addresses` array
are kept under `noaddr:<type>` pseudo-addresses (about 2,627 BTC of nonstandard outputs a node counts); a plain
`UNNEST(addresses)` silently drops them. They carry no exposure.
"""
import argparse
import csv
import datetime
import decimal
import json
import os
import sys

if __package__ in (None, ""):                       # run as a file: make the package importable
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from quantum_exposure import cube as qc  # noqa: E402

OUTPUTS = "`bigquery-public-data.crypto_bitcoin.outputs`"
INPUTS = "`bigquery-public-data.crypto_bitcoin.inputs`"
BLOCKS = "`bigquery-public-data.crypto_bitcoin.blocks`"
TRANSACTIONS = "`bigquery-public-data.crypto_bitcoin.transactions`"

USD_PER_TIB = 6.25           # BigQuery on-demand
DUST_FLOOR_SAT = 100_000     # 0.001 BTC: the floor of the second address count
RECENT_WINDOW_DAYS = 120     # per-block transaction-count completeness window (guard 2)
# Guard 3 allowance above the node's UTXO total. At equal heights the dataset sits about 250 BTC above a node: the
# genesis coinbase (50) and the two overwritten duplicate coinbases (100) the dataset keeps and a node's set does
# not, plus bare-multisig outputs attributed to EACH of their keys (about 96 BTC at block 981,866). One missing block added about
# 470 BTC of phantom supply in the 2026 hole, so 1,000 catches a hole of a few blocks while guard 2 catches any one
FUNDED_TOLERANCE_BTC = 1_000
SUBSIDY_BTC = 3.125          # the block subsidy, for the node-height lag adjustment

PROJECT = DATASET = None
QR_UTXO = QR_IN = JOIN = None
AS_OF_LABEL = "as_of_height="      # the scratch tables' description carries the build height for --skip-build
# "Now" for the activity tiers and the cube: main() points it at the as-of block's own time
NOW_SQL = "CURRENT_TIMESTAMP()"
_bq = None


def configure(project, dataset):
    """name the scratch tables: `<project>.<dataset>.qr_utxo` and `.qr_inputs`"""
    global PROJECT, DATASET, QR_UTXO, QR_IN, JOIN
    PROJECT, DATASET = project, dataset
    QR_UTXO = f"{project}.{dataset}.qr_utxo"
    QR_IN = f"{project}.{dataset}.qr_inputs"
    JOIN = f"`{QR_UTXO}` u LEFT JOIN `{QR_IN}` i USING(addr)"


def bq():
    global _bq
    if _bq is None:
        from google.cloud import bigquery
        _bq = bigquery.Client(project=PROJECT)
    return _bq


def usd(nbytes):
    return (nbytes or 0) / 2**40 * USD_PER_TIB


def dry_bytes(sql):
    from google.cloud import bigquery
    return bq().query(sql, job_config=bigquery.QueryJobConfig(dry_run=True)).total_bytes_processed or 0


def run(sql):
    j = bq().query(sql)
    list(j.result())
    return j.total_bytes_processed or 0


def rows(sql):
    return [dict(r) for r in bq().query(sql).result()]


# ── guards ──────────────────────────────────────────────────────────────────────────────────────────────────────
def state_sql():
    """(tip and whole-history completeness of `blocks`, per-block transaction-count completeness of the window)"""
    return (f"""SELECT MAX(number) AS max_height, MAX(timestamp) AS max_ts, COUNT(*) AS n_rows,
                        COUNT(DISTINCT number) AS n_distinct FROM {BLOCKS}""",
            f"""
      WITH hdr AS (
        SELECT number, transaction_count FROM {BLOCKS}
        WHERE timestamp >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL {RECENT_WINDOW_DAYS} DAY)),
      txs AS (
        SELECT block_number, COUNT(*) AS n FROM {TRANSACTIONS}
        WHERE block_timestamp_month >= DATE_TRUNC(DATE_SUB(CURRENT_DATE(), INTERVAL {RECENT_WINDOW_DAYS} DAY), MONTH)
        GROUP BY block_number)
      SELECT COUNT(*) AS checked,
             COUNTIF(t.n IS NULL) AS blocks_without_txs,
             COUNTIF(t.n IS NOT NULL AND t.n <> h.transaction_count) AS blocks_short
      FROM hdr h LEFT JOIN txs t ON t.block_number = h.number""")


def bq_state():
    q_blocks, q_txs = state_sql()
    b = rows(q_blocks)[0]
    t = rows(q_txs)[0]
    return dict(max_height=int(b["max_height"]), max_ts=b["max_ts"],
                missing_blocks=int(b["max_height"]) + 1 - int(b["n_distinct"]),
                dup_blocks=int(b["n_rows"]) - int(b["n_distinct"]),
                tx_checked=int(t["checked"]),
                tx_gap_blocks=int(t["blocks_without_txs"]) + int(t["blocks_short"]))


def validate_scan(funded_btc, bq_height, missing_blocks, dup_blocks, tx_gap_blocks,
                  node_total_btc=None, node_height=None):
    """Pure. Returns (reasons_to_refuse, warnings). Empty reasons = the scan may be written.
    BigQuery hands NUMERIC-derived sums back as decimal.Decimal: coerce before mixing with floats"""
    reasons, warnings = [], []
    funded_btc = float(funded_btc)
    if node_total_btc is not None:
        node_total_btc = float(node_total_btc)
    if missing_blocks:
        reasons.append(f"the dataset's `blocks` is missing {missing_blocks:,} height(s) below its tip {bq_height:,}")
    if dup_blocks:
        reasons.append(f"the dataset's `blocks` holds {dup_blocks:,} duplicate height row(s)")
    if tx_gap_blocks:
        reasons.append(f"{tx_gap_blocks:,} block(s) in the last {RECENT_WINDOW_DAYS} days carry fewer "
                       f"`transactions` rows than their header's transaction_count")
    if node_total_btc is None or node_height is None:
        warnings.append("no node total given: the supply-against-a-node guard was skipped")
    else:
        lag_adj = SUBSIDY_BTC * max(0, bq_height - node_height)
        allowed = node_total_btc + lag_adj + FUNDED_TOLERANCE_BTC
        offset = funded_btc - (node_total_btc - SUBSIDY_BTC * max(0, node_height - bq_height))
        warnings.append(f"unspent supply minus the node's total (lag-adjusted) = {offset:+,.0f} BTC "
                        f"(node {node_total_btc:,.0f} at {node_height:,}, dataset at {bq_height:,})")
        if funded_btc > allowed:
            reasons.append(f"unspent supply {funded_btc:,.0f} BTC exceeds the node's UTXO total {node_total_btc:,.0f} "
                           f"at {node_height:,} by {funded_btc - node_total_btc:,.0f} (allowance "
                           f"{lag_adj + FUNDED_TOLERANCE_BTC:,.0f}): spent coins are being counted as unspent")
        elif offset < -FUNDED_TOLERANCE_BTC:
            warnings.append(f"unspent supply is {-offset:,.0f} BTC BELOW the node's total: outputs are missing from "
                            f"the dataset, or it is far behind")
    return reasons, warnings


# ── the two builds ──────────────────────────────────────────────────────────────────────────────────────────────
# ONE marks the one row an output is counted on: it holds value, and it is the first of the rows a bare-multisig
# output unnests to (one per key; its BALANCE is attributed to each key, so sat_once / sat_multisig_once carry the
# value counted once)
ONE = "(o.value > 0 AND COALESCE(slot, 0) = 0)"
OUT_COLS = ("n_out", "n_p2pk", "n_p2tr", "n_multisig", "n_keyhash", "n_scripthash", "sat_once", "sat_multisig_once")
OUT_COUNT_SQL = f"""COUNTIF({ONE}) AS n_out,
             COUNTIF({ONE} AND o.type='pubkey') AS n_p2pk,
             COUNTIF({ONE} AND o.type='witness_v1_taproot') AS n_p2tr,
             COUNTIF({ONE} AND o.type='multisig') AS n_multisig,
             COUNTIF({ONE} AND o.type IN ('pubkeyhash','witness_v0_keyhash')) AS n_keyhash,
             COUNTIF({ONE} AND o.type IN ('scripthash','witness_v0_scripthash')) AS n_scripthash,
             SUM(IF({ONE}, o.value, 0)) AS sat_once,
             SUM(IF({ONE} AND o.type='multisig', o.value, 0)) AS sat_multisig_once"""


def build_utxo_sql(h):
    return f"""
      CREATE OR REPLACE TABLE `{QR_UTXO}` AS
      SELECT COALESCE(a, CONCAT('noaddr:', COALESCE(o.type, 'unknown'))) AS addr, SUM(o.value) AS bal_sat,
             SUM(IF(o.type='pubkey', o.value, 0)) AS bal_p2pk,
             SUM(IF(o.type='witness_v1_taproot', o.value, 0)) AS bal_p2tr,
             SUM(IF(o.type='multisig', o.value, 0)) AS bal_multisig,
             SUM(IF(o.type IN ('pubkeyhash','witness_v0_keyhash'), o.value, 0)) AS bal_keyhash,
             SUM(IF(o.type IN ('scripthash','witness_v0_scripthash'), o.value, 0)) AS bal_scripthash,
             {OUT_COUNT_SQL}
      FROM {OUTPUTS} o LEFT JOIN UNNEST(o.addresses) a WITH OFFSET slot
      LEFT JOIN (SELECT spent_transaction_hash, spent_output_index FROM {INPUTS} WHERE block_number <= {int(h)}) i
        ON o.transaction_hash = i.spent_transaction_hash AND o.index = i.spent_output_index
      WHERE i.spent_transaction_hash IS NULL AND COALESCE(o.type, '') != 'nulldata' AND o.block_number <= {int(h)}
      GROUP BY addr"""


def build_inputs_sql(h):
    return f"""
      CREATE OR REPLACE TABLE `{QR_IN}` AS
      SELECT a AS addr, COUNT(DISTINCT transaction_hash) AS n_input_txs,
             MAX(block_timestamp) AS last_input_ts,
             MIN(block_timestamp) AS first_input_ts
      FROM {INPUTS}, UNNEST(addresses) a WHERE block_number <= {int(h)} GROUP BY a"""


def _label(name, text, expire_days=None):
    t = bq().get_table(name)
    t.description = text
    fields = ["description"]
    if expire_days:
        t.expires = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=expire_days)
        fields.append("expires")
    bq().update_table(t, fields)


def estimate(h):
    return dry_bytes(build_utxo_sql(h)) + dry_bytes(build_inputs_sql(h))


def build(h, expire_days=None):
    q1, q2 = build_utxo_sql(h), build_inputs_sql(h)
    est = dry_bytes(q1) + dry_bytes(q2)
    print(f"[build] as of block {h:,}; dry run: {est / 2**40:.2f} TiB, about ${usd(est):.2f} at ${USD_PER_TIB}/TiB", flush=True)
    print("[1/2] the unspent set per address, balances split by script type...", flush=True)
    b1 = run(q1)
    print(f"      scanned {b1 / 2**40:.2f} TiB (about ${usd(b1):.2f})", flush=True)
    print("[2/2] per address: spending transactions and the first and last spend...", flush=True)
    b2 = run(q2)
    print(f"      scanned {b2 / 2**40:.2f} TiB (about ${usd(b2):.2f})", flush=True)
    for name in (QR_UTXO, QR_IN):
        _label(name, f"{AS_OF_LABEL}{int(h)}", expire_days)
    print(f"[build] cost about ${usd(b1 + b2):.2f}", flush=True)


def built_height():
    """the block the scratch tables were built as of (their description), or None"""
    try:
        d = [bq().get_table(n).description or "" for n in (QR_UTXO, QR_IN)]
    except Exception:
        return None
    hs = {int(x[len(AS_OF_LABEL):]) for x in d if x.startswith(AS_OF_LABEL)}
    return hs.pop() if len(hs) == 1 and all(x.startswith(AS_OF_LABEL) for x in d) else None


# ── the aggregations ────────────────────────────────────────────────────────────────────────────────────────────
# the exposed balance of an address: key-in-output types always count; key hash and script hash count once spent
EXP = "(u.bal_p2pk + u.bal_p2tr + u.bal_multisig + IF(COALESCE(i.n_input_txs,0)>=1, u.bal_keyhash + u.bal_scripthash, 0))"
# the other convention: an exposed address (by type or by any spend) counts its WHOLE balance
WHOLE = "IF(u.bal_p2pk>0 OR u.bal_p2tr>0 OR u.bal_multisig>0 OR COALESCE(i.n_input_txs,0)>=1, u.bal_sat, 0)"

CAUSES = (("p2pk", "P2PK"), ("p2tr", "Taproot (P2TR)"), ("multisig", "Bare multisig"),
          ("keyhash", "Reused key hash (P2PKH/P2WPKH)"), ("scripthash", "Reused script hash (P2SH/P2WSH)"))
ACTIVITY_TIERS = (("never", "Never spent"), ("inactive", "Inactive (over 1 year since the last spend)"),
                  ("active", "Active (spent within 1 year)"))
BALANCE_TIERS = (("1", "1 BTC or more"), ("10", "10 BTC or more"), ("100", "100 BTC or more"), ("1k", "1,000 BTC or more"))


def summary_sql():
    return f"""
      WITH j AS (SELECT u.*, COALESCE(i.n_input_txs,0) AS n_input_txs, i.last_input_ts,
                        {EXP} AS exp_bal, {WHOLE} AS whole_bal FROM {JOIN})
      SELECT COUNT(*) funded_addrs, SUM(bal_sat)/1e8 funded_btc,
        COUNTIF(bal_p2pk>0) c1_p2pk_addrs, SUM(bal_p2pk)/1e8 c1_p2pk_btc,
        COUNTIF(n_input_txs>=2) c2_reuse_addrs, SUM(IF(n_input_txs>=2,bal_sat,0))/1e8 c2_reuse_btc,
        COUNTIF(n_input_txs>=1) c2b_spent1_addrs, SUM(IF(n_input_txs>=1,bal_sat,0))/1e8 c2b_spent1_btc,
        COUNTIF(bal_p2tr>0) p2tr_addrs, SUM(bal_p2tr)/1e8 p2tr_btc,
        COUNTIF(bal_p2pk>0 OR n_input_txs>=2) union_strict_addrs,
        SUM(IF(bal_p2pk>0 OR n_input_txs>=2, bal_sat,0))/1e8 union_strict_btc,
        COUNTIF(exp_bal>0) union_loose_addrs, SUM(exp_bal)/1e8 union_loose_btc,
        COUNTIF(exp_bal>={DUST_FLOOR_SAT}) union_loose_addrs_min001,
        COUNTIF(whole_bal>0) whole_bal_exposed_addrs, SUM(whole_bal)/1e8 whole_bal_exposed_btc,
        SUM(IF(STARTS_WITH(addr, 'noaddr:'), bal_sat, 0))/1e8 unaddressed_btc
      FROM j"""


def causes_sql():
    return f"""
      WITH j AS (SELECT u.*, COALESCE(i.n_input_txs,0) AS n_input_txs FROM {JOIN})
      SELECT SUM(bal_p2pk)/1e8 p2pk, SUM(bal_p2tr)/1e8 p2tr, SUM(bal_multisig)/1e8 multisig,
             SUM(IF(n_input_txs>=1,bal_keyhash,0))/1e8 keyhash,
             SUM(IF(n_input_txs>=1,bal_scripthash,0))/1e8 scripthash,
             COUNTIF(bal_p2pk>0) n_p2pk, COUNTIF(bal_p2tr>0) n_p2tr, COUNTIF(bal_multisig>0) n_multisig,
             COUNTIF(n_input_txs>=1 AND bal_keyhash>0) n_keyhash,
             COUNTIF(n_input_txs>=1 AND bal_scripthash>0) n_scripthash
      FROM j"""


def activity_sql():
    return f"""
      WITH j AS (SELECT u.*, COALESCE(i.n_input_txs,0) AS n_input_txs, i.last_input_ts,
                        {EXP} AS exp_bal FROM {JOIN})
      SELECT
        COUNTIF(exp_bal>0 AND n_input_txs=0) n_never, SUM(IF(exp_bal>0 AND n_input_txs=0, exp_bal,0))/1e8 b_never,
        COUNTIF(exp_bal>0 AND n_input_txs>=1 AND last_input_ts >= TIMESTAMP_SUB({NOW_SQL}, INTERVAL 365 DAY)) n_active,
        SUM(IF(exp_bal>0 AND n_input_txs>=1 AND last_input_ts >= TIMESTAMP_SUB({NOW_SQL}, INTERVAL 365 DAY), exp_bal,0))/1e8 b_active,
        COUNTIF(exp_bal>0 AND n_input_txs>=1 AND last_input_ts < TIMESTAMP_SUB({NOW_SQL}, INTERVAL 365 DAY)) n_inactive,
        SUM(IF(exp_bal>0 AND n_input_txs>=1 AND last_input_ts < TIMESTAMP_SUB({NOW_SQL}, INTERVAL 365 DAY), exp_bal,0))/1e8 b_inactive
      FROM j"""


def tiers_sql():
    return f"""
      WITH j AS (SELECT {EXP} AS exp_bal FROM {JOIN})
      SELECT COUNTIF(exp_bal>=1e8) n1, SUM(IF(exp_bal>=1e8,exp_bal,0))/1e8 b1,
             COUNTIF(exp_bal>=10e8) n10, SUM(IF(exp_bal>=10e8,exp_bal,0))/1e8 b10,
             COUNTIF(exp_bal>=100e8) n100, SUM(IF(exp_bal>=100e8,exp_bal,0))/1e8 b100,
             COUNTIF(exp_bal>=1000e8) n1k, SUM(IF(exp_bal>=1000e8,exp_bal,0))/1e8 b1k
      FROM j WHERE exp_bal>0"""


def analyze():
    """(summary, breakdown): the headline row and one breakdown row per cause, activity tier and balance tier, each
    (dimension, key, label, addresses, bitcoin)"""
    s = rows(summary_sql())[0]
    bd = []
    st = rows(causes_sql())[0]
    for k, label in CAUSES:
        bd.append(("cause", k, label, int(st[f"n_{k}"]), float(st[k])))
    act = rows(activity_sql())[0]
    for k, label in ACTIVITY_TIERS:
        bd.append(("activity", k, label, int(act[f"n_{k}"]), float(act[f"b_{k}"])))
    tiers = rows(tiers_sql())[0]
    for k, label in BALANCE_TIERS:
        bd.append(("balance_tier", k, label, int(tiers[f"n{k}"]), float(tiers[f"b{k}"])))
    # outputs.value is NUMERIC in the public dataset, so every bitcoin sum arrives as decimal.Decimal
    s = {k: (float(v) if isinstance(v, decimal.Decimal) else v) for k, v in dict(s).items()}
    return s, bd


OUT_STATES = (("p2pk", True), ("p2tr", True), ("multisig", True), ("keyhash", True), ("keyhash", False),
              ("scripthash", True), ("scripthash", False), ("other", False))
OUT_MAX_STEP = 0.15       # an output count further than this from the last known level is refused


def outputs_sql():
    return f"""
          WITH j AS (SELECT u.*, COALESCE(i.n_input_txs,0) AS n_input_txs FROM {JOIN})
          SELECT SUM(n_out) n_out, SUM(sat_once) sat_once, SUM(bal_sat) bal_sat, SUM(bal_multisig) bal_multisig,
                 SUM(n_p2pk) n_p2pk, SUM(bal_p2pk) s_p2pk, SUM(n_p2tr) n_p2tr, SUM(bal_p2tr) s_p2tr,
                 SUM(n_multisig) n_multisig, SUM(sat_multisig_once) s_multisig,
                 SUM(IF(n_input_txs>=1, n_keyhash, 0)) n_kh_e, SUM(IF(n_input_txs>=1, bal_keyhash, 0)) s_kh_e,
                 SUM(IF(n_input_txs>=1, 0, n_keyhash)) n_kh_n, SUM(IF(n_input_txs>=1, 0, bal_keyhash)) s_kh_n,
                 SUM(IF(n_input_txs>=1, n_scripthash, 0)) n_sh_e, SUM(IF(n_input_txs>=1, bal_scripthash, 0)) s_sh_e,
                 SUM(IF(n_input_txs>=1, 0, n_scripthash)) n_sh_n, SUM(IF(n_input_txs>=1, 0, bal_scripthash)) s_sh_n
          FROM j"""


def analyze_outputs(s, prev_total=None):
    """({(class, exposed): (outputs, satoshis)}, note): the unspent OUTPUTS of the scan by key exposure. Rows only
    when they re-add to the scan's own totals: the value counted once must fall short of the unspent supply by
    exactly the bare-multisig value the balances attribute to more than one key, no class may be negative, and the
    total may not sit further than OUT_MAX_STEP from the last known level `prev_total`"""
    r = rows(outputs_sql())[0]
    v = {k: int(x or 0) for k, x in dict(r).items()}
    out = {("p2pk", True): (v["n_p2pk"], v["s_p2pk"]), ("p2tr", True): (v["n_p2tr"], v["s_p2tr"]),
           ("multisig", True): (v["n_multisig"], v["s_multisig"]),
           ("keyhash", True): (v["n_kh_e"], v["s_kh_e"]), ("keyhash", False): (v["n_kh_n"], v["s_kh_n"]),
           ("scripthash", True): (v["n_sh_e"], v["s_sh_e"]), ("scripthash", False): (v["n_sh_n"], v["s_sh_n"])}
    out[("other", False)] = (v["n_out"] - sum(n for n, _ in out.values()), v["sat_once"] - sum(x for _, x in out.values()))
    if min(min(n, x) for n, x in out.values()) < 0:
        return {}, f"output counts NOT written: a negative class {sorted(out.items())}"
    # value counted once against the balances: they differ by the bare-multisig value attributed to more than one key
    if (v["bal_sat"] - v["sat_once"]) != (v["bal_multisig"] - v["s_multisig"]):
        return {}, (f"output counts NOT written: value counted once is {v['sat_once']:,} sat against balances of "
                    f"{v['bal_sat']:,}; the gap is not the bare-multisig attribution ({v['bal_multisig'] - v['s_multisig']:,})")
    if abs(v["bal_sat"] / 1e8 - float(s["funded_btc"])) > 1e-4:
        return {}, f"output counts NOT written: balances {v['bal_sat'] / 1e8:,.4f} BTC against the scan's {s['funded_btc']:,.4f}"
    if prev_total and abs(v["n_out"] / prev_total - 1) > OUT_MAX_STEP:
        return {}, (f"output counts NOT written: {v['n_out']:,} outputs against {prev_total:,} at the last known level, "
                    f"further than {OUT_MAX_STEP:.0%}")
    exp = sum(n for (_c, e), (n, _x) in out.items() if e)
    return out, (f"output counts: {v['n_out']:,} unspent outputs holding value, {exp:,} with a visible key "
                 f"({exp / v['n_out'] * 100:.1f}%)")


# ── the cube ────────────────────────────────────────────────────────────────────────────────────────────────────
# One more aggregation of the same join. Every definition (types, bands, the activity bucket) is cube.py's; this SQL
# is that module applied in BigQuery. The four hashed types are told apart by the address itself (a key-hash balance
# sits on a base58 address = P2PKH or on a bech32 address = P2WPKH; likewise P2SH / P2WSH), and cube_odd_sql counts
# any balance that fits neither: it must be zero. Bare multisig keeps the scan's basis (its value is attributed to
# each of its keys) and its outputs are counted once. An address is counted once, in the cell of its leading type
def cube_sql():
    floors = qc.BAND_FLOORS
    band = "CASE " + " ".join(f"WHEN band_bal >= {lo} THEN {i}" for i, lo in reversed(list(enumerate(floors)))) + " END"
    return f"""
      WITH j AS (
        SELECT u.addr, u.bal_sat, u.bal_p2pk, u.bal_p2tr, u.bal_multisig, u.bal_keyhash, u.bal_scripthash,
               u.n_out, u.n_p2pk, u.n_p2tr, u.n_multisig, u.n_keyhash, u.n_scripthash,
               COALESCE(i.n_input_txs,0) >= 1 AS spent, {EXP} AS exp_bal,
               STARTS_WITH(u.addr, 'bc1') AS bech,
               IF(COALESCE(i.n_input_txs,0) >= 1,
                  LEAST({qc.ACT_MAX}, DIV(GREATEST(TIMESTAMP_DIFF({NOW_SQL}, i.last_input_ts, SECOND) - 1, 0), {qc.YEAR_S})),
                  {qc.ACT_NEVER}) AS act
        FROM {JOIN}),
      k AS (
        SELECT *, IF(exp_bal > 0, exp_bal, bal_sat) AS band_bal,
               bal_sat - bal_p2pk - bal_p2tr - bal_multisig - bal_keyhash - bal_scripthash AS bal_other,
               n_out - n_p2pk - n_p2tr - n_multisig - n_keyhash - n_scripthash AS n_other,
               -- the leading type: the one an exposed address is counted under, else the one it holds
               CASE WHEN bal_p2pk > 0 THEN 'p2pk' WHEN bal_p2tr > 0 THEN 'p2tr' WHEN bal_multisig > 0 THEN 'multisig'
                    WHEN bal_scripthash > 0 THEN IF(STARTS_WITH(addr, 'bc1'), 'p2wsh', 'p2sh')
                    WHEN bal_keyhash > 0 THEN IF(STARTS_WITH(addr, 'bc1'), 'p2wpkh', 'p2pkh') ELSE 'other' END AS lead
        FROM j),
      rows_ AS (
        SELECT {band} AS band, act, lead, t.stype, t.exposed, t.sat, t.n
        FROM k, UNNEST([
          STRUCT('p2pk' AS stype, TRUE AS exposed, bal_p2pk AS sat, n_p2pk AS n),
          STRUCT('p2tr', TRUE, bal_p2tr, n_p2tr),
          STRUCT('multisig', TRUE, bal_multisig, n_multisig),
          STRUCT(IF(bech, 'p2wpkh', 'p2pkh'), spent, bal_keyhash, n_keyhash),
          STRUCT(IF(bech, 'p2wsh', 'p2sh'), spent, bal_scripthash, n_scripthash),
          STRUCT('other', FALSE, bal_other, n_other)]) t
        WHERE t.sat > 0 OR t.n > 0)
      SELECT stype, exposed, band, act, COUNTIF(stype = lead) AS addrs, SUM(n) AS n, SUM(sat) AS sat
      FROM rows_ GROUP BY stype, exposed, band, act"""


def cube_odd_sql():
    """balances the address test cannot place: a key-hash or script-hash balance on an address that is neither
    base58 ('1' / '3') nor bech32 ('bc1q'). Must return zeros"""
    return f"""
      SELECT COUNTIF(bal_keyhash > 0 AND NOT (STARTS_WITH(addr, '1') OR STARTS_WITH(addr, 'bc1q'))) AS odd_keyhash,
             COUNTIF(bal_scripthash > 0 AND NOT (STARTS_WITH(addr, '3') OR STARTS_WITH(addr, 'bc1q'))) AS odd_scripthash,
             COUNTIF(bal_sat > 0) AS holding
      FROM `{QR_UTXO}`"""


def _sat(btc):
    return int(round(float(btc) * 1e8))


def scan_refs(s, bd):
    """what a cube must re-add to, from a scan's summary and breakdown rows: the keyword arguments of
    cube.against_scan"""
    cause = {k: _sat(btc) for dim, k, _l, _a, btc in bd if dim == "cause"}
    order = {k: i + 1 for i, (k, _l) in enumerate(BALANCE_TIERS)}
    tiers = {order[k]: (a, _sat(btc)) for dim, k, _l, a, btc in bd if dim == "balance_tier"}
    never = [_sat(btc) for dim, k, _l, _a, btc in bd if dim == "activity" and k == "never"]
    return dict(funded_sat=_sat(s["funded_btc"]), exposed_sat=_sat(s["union_loose_btc"]),
                exposed_addrs=s["union_loose_addrs"], by_cause=cause, tiers=tiers,
                never_sat=never[0] if never else None)


def analyze_cube(s, bd):
    """(cells, note): the cube of the scan, or no cells and the reason. Given only when it is well formed, the
    address test placed every balance, and it re-adds to the scan's summary `s` and breakdown `bd`: supply, exposed
    supply, exposed addresses, the five causes, the four balance tiers and the never-spent tier"""
    odd = rows(cube_odd_sql())[0]
    if int(odd["odd_keyhash"] or 0) or int(odd["odd_scripthash"] or 0):
        return [], (f"cube NOT written: {odd['odd_keyhash']:,} key-hash and {odd['odd_scripthash']:,} script-hash "
                    f"balances sit on an address the type test cannot place")
    cells = [qc.cell(r["stype"], r["exposed"], r["band"], r["act"], r["addrs"], r["n"], r["sat"]) for r in rows(cube_sql())]
    bad = qc.problems(cells)
    if bad:
        return [], f"cube NOT written: {'; '.join(bad[:4])}"
    # BigQuery sums NUMERIC exactly; the summary's figures went through /1e8 as floats, so allow a float's rounding
    bad = qc.against_scan(cells, tol_sat=2, **scan_refs(s, bd))
    if bad:
        return [], f"cube NOT written: {'; '.join(bad[:4])}"
    holding = int(odd["holding"] or 0)
    got = sum(c["addrs"] for c in cells)
    if got != holding:
        return [], f"cube NOT written: {got:,} addresses in the cells against {holding:,} holding value"
    k = qc.kpis(cells)
    return cells, (f"cube: {len(cells)} cells; {k['exposed_n']:,} exposed outputs on {k['exposed_addrs']:,} addresses; "
                   f"{k['migrate_blocks']:,.0f} full blocks to move them")


# ── files ───────────────────────────────────────────────────────────────────────────────────────────────────────
CUBE_COLS = ("stype", "exposed", "band", "act", "addrs", "n", "sat")


def write_cube(path, cells):
    order = {k: i for i, k in enumerate(qc.TYPE_KEYS)}
    with open(path, "w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(CUBE_COLS)
        for c in sorted(cells, key=lambda c: (order[c["stype"]], not c["exposed"], c["band"], c["act"])):
            w.writerow([c["stype"], "true" if c["exposed"] else "false", c["band"], c["act"], c["addrs"], c["n"], c["sat"]])


def read_cube(path):
    with open(path, newline="") as f:
        return [qc.cell(r["stype"], r["exposed"] == "true", r["band"], r["act"], r["addrs"], r["n"], r["sat"])
                for r in csv.DictReader(f)]


def report(s, bd, state, notes):
    print(f"\n=== Key exposure of the unspent set, as of block {state['max_height']:,} "
          f"({state['max_ts']:%Y-%m-%d %H:%M} UTC) ===")
    print(f"unspent supply: {s['funded_btc']:,.0f} BTC on {s['funded_addrs']:,} addresses "
          f"({s['unaddressed_btc']:,.1f} BTC in outputs without an address)")
    f = float(s["funded_btc"])
    print(f"EXPOSED: {s['union_loose_btc']:,.0f} BTC ({s['union_loose_btc'] / f * 100:.2f}%) on "
          f"{s['union_loose_addrs']:,} addresses ({s['union_loose_addrs_min001']:,} of 0.001 BTC or more)")
    print(f"   counting the whole balance of every exposed address: {s['whole_bal_exposed_btc']:,.0f} BTC "
          f"({s['whole_bal_exposed_btc'] / f * 100:.2f}%)")
    for dim, _k, label, addrs, btc in bd:
        print(f"   [{dim}] {label:46s} {addrs:>12,} addresses  {btc:>14,.2f} BTC")
    for n in notes:
        if n:
            print(f"   note: {n}")


def main(argv=None):
    global NOW_SQL
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--project", required=True, help="your Google Cloud project (it is billed for the queries)")
    ap.add_argument("--dataset", required=True, help="a dataset of yours for the two scratch tables (it must exist)")
    ap.add_argument("--out", default="out", help="directory for the result files")
    ap.add_argument("--dry-run", action="store_true", help="print the cost estimates (free); run and write nothing")
    ap.add_argument("--skip-build", action="store_true", help="aggregate scratch tables that already exist")
    ap.add_argument("--expire-days", type=int, default=7, help="expire the scratch tables after this many days (0 = never)")
    ap.add_argument("--node-total-btc", type=float, help="total_amount from your node's gettxoutsetinfo (guard 3)")
    ap.add_argument("--node-height", type=int, help="height of that gettxoutsetinfo")
    ap.add_argument("--prev-outputs", type=int, help="the last known count of unspent outputs holding value")
    a = ap.parse_args(argv)
    configure(a.project, a.dataset)
    if a.dry_run:
        q_blocks, q_txs = state_sql()
        g = dry_bytes(q_blocks) + dry_bytes(q_txs)
        print(f"[dry run] the two guards: {g / 2**30:.2f} GiB, about ${usd(g):.2f}")
        if not a.skip_build:
            est = estimate(10**9)                    # an upper bound on the height: the bound prunes nothing in a dry run
            print(f"[dry run] the two builds: {est / 2**40:.2f} TiB, about ${usd(est):.2f} at ${USD_PER_TIB}/TiB")
        print("[dry run] the seven aggregations read the scratch tables: about 0.5 TiB more, about $3")
        print("[dry run] nothing was built and nothing was written")
        return 0
    state = bq_state()
    print(f"[guards] dataset tip {state['max_height']:,} ({state['max_ts']:%Y-%m-%d %H:%M} UTC); "
          f"missing heights {state['missing_blocks']:,}; duplicate heights {state['dup_blocks']:,}; "
          f"last-{RECENT_WINDOW_DAYS}-day blocks checked {state['tx_checked']:,}, transaction-count gaps "
          f"{state['tx_gap_blocks']:,}", flush=True)
    pre, _ = validate_scan(0.0, state["max_height"], state["missing_blocks"], state["dup_blocks"], state["tx_gap_blocks"])
    if pre:                                          # a holed dataset is refused BEFORE the paid build
        print("REFUSED:\n" + "\n".join(f"  * {r}" for r in pre))
        return 2
    if not a.skip_build:
        build(state["max_height"], a.expire_days or None)
    else:
        h = built_height()
        if h is None:
            print("--skip-build: the scratch tables are gone or carry no as-of height. Nothing written; rebuild.")
            return 2
        if h != state["max_height"]:
            ts = rows(f"SELECT timestamp FROM {BLOCKS} WHERE number = {h}")[0]["timestamp"]
            print(f"[skip-build] the scratch tables are as of block {h:,} ({ts:%Y-%m-%d %H:%M} UTC); "
                  f"the dataset's tip is now {state['max_height']:,}", flush=True)
            state = dict(state, max_height=h, max_ts=ts)
    NOW_SQL = f"TIMESTAMP '{state['max_ts'].astimezone(datetime.timezone.utc):%Y-%m-%d %H:%M:%S+00}'"
    s, bd = analyze()
    cells, cube_note = analyze_cube(s, bd)
    out_rows, out_note = analyze_outputs(s, a.prev_outputs)
    reasons, warnings = validate_scan(s["funded_btc"], state["max_height"], state["missing_blocks"],
                                      state["dup_blocks"], state["tx_gap_blocks"], a.node_total_btc, a.node_height)
    report(s, bd, state, warnings + [out_note, cube_note])
    if reasons:
        print("REFUSED:\n" + "\n".join(f"  * {r}" for r in reasons))
        return 2
    os.makedirs(a.out, exist_ok=True)
    h = state["max_height"]
    doc = {"method_version": qc.METHOD_VERSION, "height": h,
           "block_time_utc": state["max_ts"].astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "summary": s,
           "breakdown": [{"dimension": d, "key": k, "label": lab, "addresses": n, "btc": btc} for d, k, lab, n, btc in bd],
           "outputs": [{"cls": c, "exposed": e, "n": out_rows[(c, e)][0], "sat": out_rows[(c, e)][1]}
                       for c, e in OUT_STATES if out_rows],
           "cube_cells": len(cells), "notes": [n for n in warnings + [out_note, cube_note] if n]}
    with open(os.path.join(a.out, f"scan_{h}.json"), "w") as f:
        json.dump(doc, f, indent=1)
    if cells:
        write_cube(os.path.join(a.out, f"cube_{h}.csv"), cells)
    print(f"wrote {a.out}/scan_{h}.json" + (f" and cube_{h}.csv" if cells else " (no cube: see the note)"))
    return 0 if cells and out_rows else 3


if __name__ == "__main__":
    sys.exit(main())
