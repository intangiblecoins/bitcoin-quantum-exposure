#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Write explorer/index.html: one self-contained page that explores a cube under four filters.

    python3 tools/build_explorer.py [--cube data/cube_981866.csv] [--out explorer/index.html]

The page carries the cube as one inert JSON block (totals by script type x key exposed x balance band x years since
the last spend: no address, no holder) and explorer/qx.js, inlined, re-adds it when a filter changes. The first
paint is rendered here by quantum_exposure/view.py, the script's Python twin, so the page reads the same before and
after the first change. It loads nothing from the network and opens from a file. Standard library only.
"""
import argparse
import csv
import html
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from quantum_exposure import cube as qc, scan, view  # noqa: E402

CSS = """
:root{--bg:#fff;--fg:#1f2328;--mut:#59636e;--line:#d1d9e0;--card:#f6f8fa;--hot:#b35900}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--fg:#e6edf3;--mut:#9198a1;--line:#30363d;--card:#151b23;--hot:#f7931a}}
*{box-sizing:border-box}
body{margin:0 auto;max-width:980px;padding:24px 16px 48px;background:var(--bg);color:var(--fg);
 font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif}
h1{font-size:24px;margin:0 0 4px}h2{font-size:17px;margin:28px 0 10px}
p.lead,p.note{color:var(--mut);margin:6px 0 16px}p.note{font-size:13px}
.flt{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:16px 0}
.flt .f span{display:block;font-size:12px;color:var(--mut);margin-bottom:4px}
.flt select{width:100%;padding:7px 8px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--fg);font:inherit}
.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 14px}
.card .lbl{font-size:12px;color:var(--mut)}.card .val{font-size:22px;font-weight:600;margin:2px 0}
.card .val.hot{color:var(--hot)}.card .sub{font-size:12px;color:var(--mut)}
.legend{display:flex;flex-wrap:wrap;gap:14px;font-size:12px;color:var(--mut);margin:0 0 10px}
.legend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:5px}
.row{display:grid;grid-template-columns:120px 1fr 230px;gap:10px;align-items:center;margin:6px 0}
.row .name{font-size:13px}.row .num{font-size:13px;text-align:right;white-space:nowrap}.row .lg{color:var(--mut)}
.track{display:flex;height:18px;background:var(--card);border-radius:3px;overflow:hidden}
.seg{height:100%}
@media (max-width:720px){.flt,.cards{grid-template-columns:repeat(2,1fr)}.row{grid-template-columns:86px 1fr}.row .num{grid-column:1/-1;text-align:left}}
"""

PAGE_JS = """
(function () {
  var qx = document.getElementById('qx'), model = JSON.parse(document.getElementById('qx-data').textContent);
  function refresh() {
    var f = {type: '', band: 0, act: 'all', years: 1}, s = qx.querySelectorAll('select[data-f]'), i, k;
    for (i = 0; i < s.length; i++) {
      k = s[i].getAttribute('data-f');
      f[k] = (k === 'band' || k === 'years') ? Number(s[i].value) : s[i].value;
    }
    var v = QX.view(model, f), q = document.querySelectorAll('[data-q]');
    for (i = 0; i < q.length; i++) { k = q[i].getAttribute('data-q'); if (typeof v[k] === 'string') q[i].textContent = v[k]; }
    var rows = document.querySelectorAll('[data-qr]');
    for (i = 0; i < rows.length; i++) {
      var r = v.rows[Number(rows[i].getAttribute('data-qr'))], seg = rows[i].querySelectorAll('.seg');
      if (!r) continue;
      for (k = 0; k < seg.length && k < 4; k++) { seg[k].style.width = r.w[k].toFixed(2) + '%'; seg[k].setAttribute('title', r.tips[k]); }
      rows[i].querySelector('.num .v').textContent = r.num;
      rows[i].querySelector('.num .lg').textContent = r.pct;
    }
    qx.querySelector('select[data-f="years"]').disabled = (f.act === 'all' || f.act === 'never');
  }
  qx.addEventListener('change', refresh);
})();
"""


def e(v):
    return html.escape(str(v), quote=True)


def page(cells, height, when):
    bad = qc.problems(cells)
    if bad:
        raise SystemExit(f"the cube is malformed: {bad[:3]}")
    m = view.model(cells)
    v = view.view(m)

    def sel(key, said, options, value):
        opts = "".join(f'<option value="{e(val)}"{" selected" if val == value else ""}>{e(name)}</option>' for val, name in options)
        off = " disabled" if key == "years" else ""          # it matters only once Inactive or Active is chosen
        return f'<div class="f"><span>{e(said)}</span><select data-f="{e(key)}" aria-label="{e(said)}"{off}>{opts}</select></div>'

    controls = ('<div class="flt" id="qx">'
                + sel("band", "Balance of the address",
                      [(i, n.replace(" or More", " or more").replace("All Balances", "Any")) for i, n in qc.BAND_FILTERS], 0)
                + sel("type", "Script type", [("", "All")] + [(t[0], t[1]) for t in m["types"]], "")
                + sel("act", "Spend activity of the address", list(view.ACTIVITY), "all")
                + sel("years", "Inactive means no spend for", [(i, f"{i} year" + ("" if i == 1 else "s")) for i in range(1, qc.ACT_MAX + 1)], 1)
                + "</div>")

    def card(lbl, q, cls=""):
        return (f'<div class="card"><div class="lbl">{e(lbl)}</div><div class="{("val " + cls).strip()}" data-q="{q}">{e(v[q])}</div>'
                f'<div class="sub" data-q="{q}Sub">{e(v[q + "Sub"])}</div></div>')

    cards = ('<div class="cards" aria-live="polite">' + card("Bitcoin matching the filters", "supply")
             + card("Key-exposed", "exposed", "hot") + card("Exposed addresses", "eaddrs")
             + card("Full blocks to move the exposed part", "blocks") + "</div>")
    legend = '<div class="legend">' + "".join(f'<span><i style="background:{e(c)}"></i>{e(n)}</span>' for n, c in view.STATES) + "</div>"
    rows = []
    for i, (t, r) in enumerate(zip(m["types"], v["rows"])):
        segs = "".join(f'<div class="seg" style="width:{w:.2f}%;background:{e(view.STATES[j][1])}" title="{e(tp)}"></div>'
                       for j, (w, tp) in enumerate(zip(r["w"], r["tips"])))
        rows.append(f'<div class="row" data-qr="{i}"><div class="name">{e(t[1])}</div>'
                    f'<div class="track" role="group" aria-label="{e(t[1])}">{segs}</div>'
                    f'<div class="num"><span class="v">{e(r["num"])}</span><span class="lg">{e(r["pct"])}</span></div></div>')
    data = json.dumps(m, separators=(",", ":")).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    with open(os.path.join(ROOT, "explorer", "qx.js")) as f:
        qx = re.sub(r"\nif \(typeof module[^\n]*\n?$", "\n", f.read())           # the node export has no use in a page
    note = (f"Counted as of block {height:,} ({e(when)} UTC), method {e(qc.METHOD_VERSION)}. Every figure follows the "
            "filters. The balance is the exposed balance of the address when it has one, otherwise its whole balance. "
            "Activity is whole 365-day years since the address last spent, as of that block. An address that has never "
            "spent is exposed only when the key is written in the output itself (P2PK, P2TR, bare multisig). Block "
            f"space: each output is spent as one input at the average size measured for its script type "
            f"({qc.IN_VB['p2tr']:.0f} virtual bytes for a Taproot key spend, {qc.IN_VB['p2wpkh']:.0f} for P2WPKH, "
            f"{qc.IN_VB['p2pkh']:.0f} for P2PKH), and each address adds one transaction and one new "
            f"{qc.OUT_VB:.0f}-vbyte output. A block holds {qc.BLOCK_VB:,} virtual bytes and {qc.BLOCKS_PER_DAY} blocks "
            "are expected a day. These are floors: a post-quantum signature is several times larger than today's, "
            "ordinary payments need the same space, and a holder may move in more than one transaction.")
    return ("<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<title>Bitcoin key exposure explorer</title>"
            f"<style>{CSS}</style></head><body>\n"
            "<h1>Bitcoin key exposure explorer</h1>\n"
            "<p class=\"lead\">How much bitcoin sits behind a public key that is already on chain, by script type, "
            "balance and spend activity of the holding address.</p>\n"
            + controls + "\n" + cards + "\n<h2>Supply by script type and key exposure</h2>\n" + legend
            + '<div class="bars">' + "".join(rows) + "</div>\n"
            + f'<p class="note">{note}</p>\n'
            + f'<script type="application/json" id="qx-data">{data}</script>\n'
            + f"<script>\n{qx}{PAGE_JS}</script>\n</body></html>\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cube", help="a cube CSV (default: the newest data/cube_<height>.csv)")
    ap.add_argument("--out", default=os.path.join(ROOT, "explorer", "index.html"))
    a = ap.parse_args()
    path = a.cube
    if not path:
        names = sorted((int(m.group(1)), n) for n in os.listdir(os.path.join(ROOT, "data"))
                       if (m := re.fullmatch(r"cube_(\d+)\.csv", n)))
        path = os.path.join(ROOT, "data", names[-1][1])
    height = int(re.search(r"cube_(\d+)\.csv$", path).group(1))
    when = ""
    with open(os.path.join(ROOT, "data", "weekly_scans.csv"), newline="") as f:
        for r in csv.DictReader(f):
            if int(r["height"]) == height:
                when = r["block_time_utc"].replace("T", " ").replace("Z", "")[:16]
    if not when:
        raise SystemExit(f"data/weekly_scans.csv has no scan at block {height}")
    out = page(scan.read_cube(path), height, when)
    with open(a.out, "w") as f:
        f.write(out)
    print(f"wrote {a.out} ({len(out):,} bytes) from {os.path.relpath(path, ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
