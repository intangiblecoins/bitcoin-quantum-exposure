# SPDX-License-Identifier: MIT
"""The cube: one definition of what every figure in this repository means.

The cube is the unspent set cut four ways at one block: script type x key exposed x balance band of the holding
address x years since that address last spent. Each cell carries addresses, unspent outputs holding value, and
satoshis. The scan (scan.py) writes it, the explorer (view.py and explorer/qx.js) reads it, and verify.py checks
it. Everything that decides what a cell means lives here, so the writer and the readers cannot drift:

  * TYPES         the six script types a filter shows, plus bare multisig and other
  * BANDS         disjoint balance bands; a filter "1 BTC or more" is the bands from index 1 up
  * activity      -1 = the address has never spent; else whole years since its last spend, capped at ACT_MAX
  * the migration model: full blocks needed to move a set of outputs (measured virtual bytes per input by type,
    one transaction and one 43-vbyte output per address)

Pure: no database, no network, no clock. tests/test_cube.py pins it.
"""
from __future__ import annotations

METHOD_VERSION = "2026-12-28"       # printed beside the as-of block; bump when a definition below changes

# script type key, display name, whether the public key is in the output itself
TYPES = (
    ("p2pk", "P2PK", True),
    ("p2pkh", "P2PKH", False),
    ("p2sh", "P2SH", False),
    ("p2wpkh", "P2WPKH", False),
    ("p2wsh", "P2WSH", False),
    ("p2tr", "P2TR", True),
    ("multisig", "Bare Multisig", True),
    ("other", "Other", False),
)
TYPE_KEYS = tuple(k for k, _n, _e in TYPES)
TYPE_NAME = {k: n for k, n, _e in TYPES}
KEY_IN_OUTPUT = tuple(k for k, _n, e in TYPES if e)          # exposed whatever the address has done
HASHED = ("p2pkh", "p2sh", "p2wpkh", "p2wsh")                 # exposed once the address has spent
NEVER_EXPOSED = ("other",)                                    # no key is read from them

SAT = 100_000_000
# balance bands of the holding address, disjoint, by lower bound in satoshis. The band of an address is set by its
# EXPOSED balance when it has one, else by its whole balance (so "exposed addresses holding 1 BTC or more" re-adds
# to the scan's own balance tiers)
BANDS = ((0, "Under 1 BTC"), (1 * SAT, "1 to 10 BTC"), (10 * SAT, "10 to 100 BTC"), (100 * SAT, "100 to 1,000 BTC"),
         (1000 * SAT, "1,000 BTC or More"))
BAND_FLOORS = tuple(lo for lo, _n in BANDS)
BAND_FILTERS = ((0, "All Balances"), (1, "1 BTC or More"), (2, "10 BTC or More"), (3, "100 BTC or More"),
                (4, "1,000 BTC or More"))        # (first band index, name): the nested thresholds a page offers

ACT_NEVER = -1
ACT_MAX = 10                        # ten or more years since the last spend share one bucket
YEAR_S = 365 * 86400                # a "year" of inactivity is 365 days, as in the scan's activity tiers
ACTIVITY = ("all", "never", "inactive", "active")
ACTIVITY_NAME = {"all": "All", "never": "Never Spent", "inactive": "Inactive", "active": "Active"}

# The migration model. Mean virtual bytes to spend one output of each type, measured over 381,782 inputs in 48
# blocks sampled between blocks 974,800 and 978,748 (data/input_sizes_978754.json; tools/input_sizes.py measures
# them again from any node)
IN_VB = {
    "p2pk": 114.0,          # standard layout (outpoint 36 + scriptSig 1 + push 1 + signature ~72 + sequence 4)
    "p2pkh": 147.75,
    "p2sh": 109.66,
    "p2wpkh": 67.75,
    "p2wsh": 102.43,
    "p2tr": 57.55,          # key path
    "multisig": 115.0,      # 1-of-n bare multisig: OP_0 + one signature
    "other": 148.0,         # assume a P2PKH-sized spend
}
TX_OVERHEAD_VB = 10.5       # version 4 + locktime 4 + input and output counts 1 + 1, segwit marker and flag 0.5
OUT_VB = 43.0               # one new output: value 8 + script length 1 + 34-byte witness program (as P2TR)
SHELL_VB = TX_OVERHEAD_VB + OUT_VB
BLOCK_VB = 1_000_000        # 4,000,000 weight units
BLOCKS_PER_DAY = 144


def band_of(sat: int) -> int:
    """index into BANDS of a balance in satoshis"""
    b = 0
    for i, lo in enumerate(BAND_FLOORS):
        if sat >= lo:
            b = i
    return b


def act_of(seconds_since_last_spend) -> int:
    """the activity bucket: ACT_NEVER for an address that has never spent (None), else whole 365-day years since its
    last spend, capped at ACT_MAX. A spend exactly 365 days ago is still year 0, as in the scan's
    `last >= now - 365 days`"""
    if seconds_since_last_spend is None:
        return ACT_NEVER
    s = max(int(seconds_since_last_spend) - 1, 0)
    return min(s // YEAR_S, ACT_MAX)


def cell(stype, exposed, band, act, addrs, n, sat) -> dict:
    return {"stype": str(stype), "exposed": bool(exposed), "band": int(band), "act": int(act),
            "addrs": int(addrs or 0), "n": int(n or 0), "sat": int(sat or 0)}


def _act_ok(act: int, activity: str, years: int) -> bool:
    if activity == "all":
        return True
    if activity == "never":
        return act == ACT_NEVER
    if activity == "active":
        return 0 <= act < years
    if activity == "inactive":
        return act >= years
    raise ValueError(f"activity {activity!r}")


def select(cells, *, types=None, min_band: int = 0, activity: str = "all", years: int = 1):
    """the cells a filter keeps. `types` = an iterable of type keys (None = all); `min_band` = the first band kept;
    `activity` in ACTIVITY with the inactive line at `years` (1..ACT_MAX)"""
    if not 1 <= int(years) <= ACT_MAX:
        raise ValueError(f"years {years!r}")
    keep = set(TYPE_KEYS if types is None else types)
    return [c for c in cells if c["stype"] in keep and c["band"] >= min_band and _act_ok(c["act"], activity, int(years))]


def migration_vb(cells) -> float:
    """virtual bytes to move every output of `cells`: each output is one input of its type's measured size, and each
    address adds one transaction shell and one new output. A bare-multisig output is its own script, so each is its
    own transaction (its `addrs` are public-key slots, not holders)"""
    vb = 0.0
    for c in cells:
        txs = c["n"] if c["stype"] == "multisig" else c["addrs"]
        vb += c["n"] * IN_VB[c["stype"]] + txs * SHELL_VB
    return vb


def blocks_for(vb: float, share: float = 1.0) -> float:
    """full blocks to carry `vb` when migrations get `share` of every block"""
    return vb / (BLOCK_VB * share)


def kpis(cells, **flt) -> dict:
    """the figures of one filter: supply, the exposed part of it, and the block space to move that part"""
    sel = select(cells, **flt)
    exp = [c for c in sel if c["exposed"]]
    vb = migration_vb(exp)
    return {
        "supply_sat": sum(c["sat"] for c in sel), "addrs": sum(c["addrs"] for c in sel), "n": sum(c["n"] for c in sel),
        "exposed_sat": sum(c["sat"] for c in exp), "exposed_addrs": sum(c["addrs"] for c in exp),
        "exposed_n": sum(c["n"] for c in exp),
        "migrate_vb": vb, "migrate_blocks": blocks_for(vb), "migrate_days": blocks_for(vb) / BLOCKS_PER_DAY,
    }


def by_type(cells, *, years: int = 1, **flt) -> list:
    """one row per script type under a filter, in TYPES order: the type's supply split into exposed and never spent,
    exposed and inactive, exposed and active, and not exposed (satoshis), with outputs and addresses of the exposed
    part"""
    sel = select(cells, years=years, **flt)
    out = []
    for k in TYPE_KEYS:
        mine = [c for c in sel if c["stype"] == k]
        exp = [c for c in mine if c["exposed"]]
        out.append({
            "stype": k, "name": TYPE_NAME[k],
            "never_sat": sum(c["sat"] for c in exp if c["act"] == ACT_NEVER),
            "inactive_sat": sum(c["sat"] for c in exp if c["act"] >= years),
            "active_sat": sum(c["sat"] for c in exp if 0 <= c["act"] < years),
            "hidden_sat": sum(c["sat"] for c in mine if not c["exposed"]),
            "exposed_n": sum(c["n"] for c in exp), "exposed_addrs": sum(c["addrs"] for c in exp),
            "n": sum(c["n"] for c in mine), "addrs": sum(c["addrs"] for c in mine),
        })
    return out


def problems(cells) -> list:
    """what is wrong with a cube on its own terms (no reference needed): empty list = well formed"""
    bad = []
    seen = set()
    for c in cells:
        k = (c["stype"], c["exposed"], c["band"], c["act"])
        if k in seen:
            bad.append(f"duplicate cell {k}")
        seen.add(k)
        if c["stype"] not in TYPE_KEYS:
            bad.append(f"unknown script type {c['stype']!r}")
        elif c["exposed"] and c["stype"] in NEVER_EXPOSED:
            bad.append(f"an exposed cell of type {c['stype']}")
        elif not c["exposed"] and c["stype"] in KEY_IN_OUTPUT:
            bad.append(f"a hidden cell of type {c['stype']}: its key is in the output")
        elif c["exposed"] and c["stype"] in HASHED and c["act"] == ACT_NEVER:
            bad.append(f"an exposed {c['stype']} cell on addresses that never spent")
        elif not c["exposed"] and c["stype"] in HASHED and c["act"] != ACT_NEVER:
            bad.append(f"a hidden {c['stype']} cell on addresses that have spent")
        if not 0 <= c["band"] < len(BANDS):
            bad.append(f"band {c['band']} out of range")
        if not ACT_NEVER <= c["act"] <= ACT_MAX:
            bad.append(f"activity {c['act']} out of range")
        if min(c["addrs"], c["n"], c["sat"]) < 0:
            bad.append(f"a negative figure in {k}")
    return sorted(set(bad))


def against_scan(cells, *, funded_sat=None, exposed_sat=None, exposed_addrs=None, by_cause=None, tiers=None,
                 never_sat=None, tol_sat: int = 0) -> list:
    """how a cube differs from the scan it belongs to: empty list = it re-adds. `by_cause` = {'p2pk' | 'p2tr' |
    'multisig' | 'keyhash' | 'scripthash': exposed satoshis}; `tiers` = {first band index: (exposed addresses,
    exposed satoshis)}; `never_sat` = exposed satoshis on addresses that never spent. Each reference is checked only
    when given"""
    bad = []

    def cmp(what, got, want):
        if want is not None and abs(int(got) - int(want)) > tol_sat:
            bad.append(f"{what}: cube {int(got):,} against the scan's {int(want):,}")

    exp = [c for c in cells if c["exposed"]]
    cmp("supply", sum(c["sat"] for c in cells), funded_sat)
    cmp("exposed supply", sum(c["sat"] for c in exp), exposed_sat)
    if exposed_addrs is not None and sum(c["addrs"] for c in exp) != int(exposed_addrs):
        bad.append(f"exposed addresses: cube {sum(c['addrs'] for c in exp):,} against the scan's {int(exposed_addrs):,}")
    fold = {"p2pk": ("p2pk",), "p2tr": ("p2tr",), "multisig": ("multisig",), "keyhash": ("p2pkh", "p2wpkh"),
            "scripthash": ("p2sh", "p2wsh")}
    for cause, want in (by_cause or {}).items():
        cmp(f"exposed {cause}", sum(c["sat"] for c in exp if c["stype"] in fold[cause]), want)
    for first, (n_want, sat_want) in (tiers or {}).items():
        mine = [c for c in exp if c["band"] >= first]
        cmp(f"exposed supply in bands {first}+", sum(c["sat"] for c in mine), sat_want)
        if sum(c["addrs"] for c in mine) != int(n_want):
            bad.append(f"exposed addresses in bands {first}+: cube {sum(c['addrs'] for c in mine):,} against the scan's {int(n_want):,}")
    cmp("exposed supply on addresses that never spent", sum(c["sat"] for c in exp if c["act"] == ACT_NEVER), never_sat)
    return bad
