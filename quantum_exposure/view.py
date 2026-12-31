# SPDX-License-Identifier: MIT
"""What the explorer shows under one filter, in Python: the twin of explorer/qx.js.

The explorer page carries the cube as one inert JSON block (the "model") and its script re-adds it when a filter
changes. This module builds that model from cube cells and computes the same view, with the same rounding and the
same words, so a page can be rendered before any script runs and the two can be tested against each other
(tests/test_view.py runs both over a grid of filters in node).
"""
from __future__ import annotations

import math

from . import cube as qc

# the stacked bars' segments, left to right: (name, color)
STATES = (
    ("Exposed, address never spent", "#F7931A"),
    ("Exposed, inactive", "#E3B341"),
    ("Exposed, active", "#4C8DF6"),
    ("Not exposed", "#8B949E"),
)
TYPE_NAMES = {"multisig": "Bare multisig", "other": "Other scripts"}     # the rest print as cube.TYPES names them
ACTIVITY = (("all", "Any"), ("never", "Never spent"), ("inactive", "Inactive"), ("active", "Active"))


def _int(x) -> str:
    """a whole number rounded half up, as the script rounds it (Python's own rounding is half to even)"""
    return f"{math.floor(x + 0.5):,}"


def _fix1(x) -> str:
    t = math.floor(x * 10 + 0.5)
    return f"{t // 10:,}.{t % 10}"


def _pct1(a, b) -> str:
    return _fix1(a / b * 100) + "%" if b else "0.0%"


def _span(days) -> str:
    if days >= 1:
        return _fix1(days) + " days"
    if days * 24 >= 1:
        return _fix1(days * 24) + " hours"
    return _int(days * 1440) + " minutes"


def model(cells) -> dict:
    """the cube as the script reads it: types, states, the migration model's constants and one row a cell"""
    order = {k: i for i, k in enumerate(qc.TYPE_KEYS)}
    return {"types": [[k, TYPE_NAMES.get(k, n)] for k, n, _e in qc.TYPES],
            "states": [[n, c] for n, c in STATES],
            "vb": [qc.IN_VB[k] for k in qc.TYPE_KEYS], "shell": qc.SHELL_VB, "block": qc.BLOCK_VB,
            "perday": qc.BLOCKS_PER_DAY,
            "c": [[order[c["stype"]], 1 if c["exposed"] else 0, c["band"], c["act"], c["addrs"], c["n"], c["sat"]]
                  for c in cells if c["stype"] in order]}


def view(m, *, stype="", band=0, act="all", years=1) -> dict:
    """the four cards' texts and one row per script type under one filter. The Python twin of QX.view"""
    names = [t[0] for t in m["types"]]
    cells = [qc.cell(names[c[0]], c[1], c[2], c[3], c[4], c[5], c[6]) for c in m["c"]]
    flt = dict(types=[stype] if stype else None, min_band=int(band), activity=act, years=int(years))
    k, every_ = qc.kpis(cells, **flt), qc.kpis(cells)
    rows = qc.by_type(cells, **flt)
    blocks, days = k["migrate_blocks"], k["migrate_days"]
    v = {"supply": _int(k["supply_sat"] / 1e8) + " BTC",
         "supplySub": f"{k['addrs']:,} addresses \u00b7 {k['n']:,} unspent outputs",
         "exposed": _int(k["exposed_sat"] / 1e8) + " BTC",
         "exposedSub": f"{_pct1(k['exposed_sat'], k['supply_sat'])} of the matching supply \u00b7 "
                       f"{_pct1(k['exposed_sat'], every_['exposed_sat'])} of all key-exposed bitcoin",
         "eaddrs": f"{k['exposed_addrs']:,}",
         "eaddrsSub": f"{_pct1(k['exposed_addrs'], every_['exposed_addrs'])} of all exposed addresses \u00b7 "
                      f"{k['exposed_n']:,} outputs",
         "blocks": _int(blocks) if blocks >= 1 else ("under 1" if blocks > 0 else "0"),
         "blocksSub": f"{_span(days)} of full blocks \u00b7 {_span(days * 4)} at a quarter of every block",
         "rows": []}
    parts = [[r["never_sat"], r["inactive_sat"], r["active_sat"], r["hidden_sat"]] for r in rows]
    top = max((sum(p) for p in parts), default=0)
    for i, p in enumerate(parts):
        t, e = sum(p), sum(p[:3])
        v["rows"].append({
            "w": [(x / top * 100 if top else 0.0) for x in p],
            "tips": [f"{m['types'][i][1]}\n{m['states'][j][0]}\n{_int(x / 1e8)} BTC\n"
                     f"{_pct1(x, t)} of this script type under the filters" for j, x in enumerate(p)],
            "num": _int(t / 1e8) + " BTC", "pct": (f" \u00b7 {_pct1(e, t)} exposed" if t > 0 else "")})
    return v
