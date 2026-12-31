#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Measure what it costs, in virtual bytes, to spend each kind of output today, from a sample of recent blocks.

    python3 tools/input_sizes.py --node http://127.0.0.1:8332 [--blocks 48] [--span 4032] [--out input_sizes.json]

Reads blocks from a Bitcoin Core node over its REST interface (start the node with `rest=1`; no credentials are
used) and sizes every input exactly: non-witness bytes (outpoint 36 + scriptSig length prefix + scriptSig +
sequence 4) count four weight units each and witness bytes count one. Script-hash spends are classified by what
they reveal (P2SH-P2WPKH, P2SH-P2WSH, m-of-n multisig, other) and Taproot spends by path.

The migration model in quantum_exposure/cube.py (IN_VB) uses the count-weighted mean per type, with the key-path
mean for Taproot. data/input_sizes_978754.json is the measurement those constants came from. Standard library only.
"""
import argparse
import collections
import json
import statistics
import sys
import time
import urllib.request


def get(node, path, timeout=300):
    for attempt in range(3):
        try:
            with urllib.request.urlopen(node.rstrip("/") + path, timeout=timeout) as r:
                return json.load(r)
        except Exception as e:                      # a slow link: back off, then try again
            if attempt == 2:
                raise
            print(f"{path}: {e!r}; retry {attempt + 1}", flush=True)
            time.sleep(5 * (attempt + 1))


def varint_len(n):
    return 1 if n < 0xfd else 3 if n <= 0xffff else 5 if n <= 0xffffffff else 9


def pushes(hexscript):
    """the data pushes of a push-only script (scriptSig), or None if it has any other opcode"""
    b = bytes.fromhex(hexscript)
    i, out = 0, []
    while i < len(b):
        op = b[i]
        i += 1
        if op == 0:
            out.append(b"")
        elif op <= 75:
            out.append(b[i:i + op])
            i += op
        elif op == 76:
            n = b[i]
            out.append(b[i + 1:i + 1 + n])
            i += 1 + n
        elif op == 77:
            n = int.from_bytes(b[i:i + 2], "little")
            out.append(b[i + 2:i + 2 + n])
            i += 2 + n
        elif op == 78:
            n = int.from_bytes(b[i:i + 4], "little")
            out.append(b[i + 4:i + 4 + n])
            i += 4 + n
        else:
            return None
    return out


def multisig_kind(script):
    """'2-of-3 multisig' for a bare CHECKMULTISIG script, else None"""
    if len(script) < 3 or script[-1] != 0xae:
        return None
    m, n = script[0], script[-2]
    if not (0x51 <= m <= 0x60 and 0x51 <= n <= 0x60):
        return None
    return f"{m - 0x50}-of-{n - 0x50} multisig"


def classify(vin):
    t = vin["prevout"]["scriptPubKey"]["type"]
    ss = vin.get("scriptSig", {}).get("hex", "")
    wit = vin.get("txinwitness", [])
    if t == "pubkeyhash":
        p = pushes(ss) or []
        return t, ("P2PKH, uncompressed key" if p and len(p[-1]) == 65 else "P2PKH, compressed key")
    if t == "witness_v1_taproot":
        items = list(wit)
        if len(items) > 1 and len(items[-1]) >= 2 and bytes.fromhex(items[-1])[0] == 0x50:
            items = items[:-1]                              # the annex
        return t, ("P2TR key path" if len(items) == 1 else "P2TR script path")
    if t == "scripthash":
        p = pushes(ss)
        if p and len(p) == 1 and len(p[0]) == 22 and p[0][:2] == b"\x00\x14":
            return t, "P2SH-P2WPKH"
        if p and len(p) == 1 and len(p[0]) == 34 and p[0][:2] == b"\x00\x20":
            ws = bytes.fromhex(wit[-1]) if wit else b""
            k = multisig_kind(ws)
            return t, f"P2SH-P2WSH, {k}" if k else "P2SH-P2WSH, other"
        if p:
            k = multisig_kind(p[-1])
            return t, f"P2SH, {k}" if k else "P2SH, other"
        return t, "P2SH, other"
    if t == "witness_v0_scripthash":
        ws = bytes.fromhex(wit[-1]) if wit else b""
        k = multisig_kind(ws)
        return t, f"P2WSH, {k}" if k else "P2WSH, other"
    return t, t


def input_size(vin, segwit):
    """(non-witness bytes, witness bytes) of one input; a transaction without any witness has no witness bytes"""
    ss = bytes.fromhex(vin.get("scriptSig", {}).get("hex", ""))
    nonwit = 36 + varint_len(len(ss)) + len(ss) + 4
    if not segwit:
        return nonwit, 0
    wit = [bytes.fromhex(w) for w in vin.get("txinwitness", [])]
    wbytes = varint_len(len(wit)) + sum(varint_len(len(w)) + len(w) for w in wit)
    return nonwit, wbytes


def summ(xs):
    xs = sorted(xs)
    return {"n": len(xs), "mean": statistics.fmean(xs), "median": xs[len(xs) // 2], "p10": xs[len(xs) // 10],
            "p90": xs[(9 * len(xs)) // 10]}


def measure(node, blocks, span):
    tip = get(node, "/rest/chaininfo.json")["blocks"]
    heights = [tip - 6 - round(i * span / blocks) for i in range(blocks)]
    by_type = collections.defaultdict(list)                 # prevout type: [virtual bytes]
    by_kind = collections.defaultdict(list)                 # finer kind: [virtual bytes]
    overhead, n_tx = [], 0
    t0 = time.time()
    for k, h in enumerate(heights):
        bh = get(node, f"/rest/blockhashbyheight/{h}.json")["blockhash"]
        b = get(node, f"/rest/block/{bh}.json")
        for tx in b["tx"][1:]:                               # skip the coinbase
            if "prevout" not in tx["vin"][0]:
                raise SystemExit("this node's REST block JSON carries no prevout: a newer Bitcoin Core is needed (measured with 32.1)")
            segwit = any(v.get("txinwitness") for v in tx["vin"])
            ins_vb = 0.0
            for v in tx["vin"]:
                nw, w = input_size(v, segwit)
                vb = nw + w / 4
                ins_vb += vb
                t, kind = classify(v)
                by_type[t].append(vb)
                by_kind[kind].append(vb)
            outs_vb = sum(8 + varint_len(len(o["scriptPubKey"]["hex"]) // 2) + len(o["scriptPubKey"]["hex"]) // 2 for o in tx["vout"])
            n_tx += 1
            overhead.append(tx["weight"] / 4 - ins_vb - outs_vb)
        print(f"{k + 1}/{len(heights)} block {h}: {len(b['tx']):,} transactions ({time.time() - t0:.0f} s)", flush=True)
    return {"tip": tip, "heights": heights, "inputs": sum(len(v) for v in by_type.values()), "transactions": n_tx,
            "by_type": {t: summ(v) for t, v in by_type.items()},
            "by_kind": {k: summ(v) for k, v in by_kind.items()},
            "tx_overhead_vb": summ(overhead)}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--node", default="http://127.0.0.1:8332", help="the node's REST base URL")
    ap.add_argument("--blocks", type=int, default=48)
    ap.add_argument("--span", type=int, default=4032, help="sample evenly over this many blocks back from the tip")
    ap.add_argument("--out", help="write the measurement here as JSON")
    a = ap.parse_args()
    out = measure(a.node, a.blocks, a.span)
    if a.out:
        with open(a.out, "w") as f:
            json.dump(out, f, indent=1)
        print("wrote", a.out)
    for t, s in sorted(out["by_type"].items(), key=lambda x: -x[1]["n"]):
        print(f"{t:24s} n={s['n']:>8,} mean={s['mean']:7.2f} median={s['median']:7.2f}")
    for k, s in sorted(out["by_kind"].items(), key=lambda x: -x[1]["n"]):
        print(f"  {k:34s} n={s['n']:>8,} mean={s['mean']:7.2f} median={s['median']:7.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
