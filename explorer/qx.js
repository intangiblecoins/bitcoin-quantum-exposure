/* SPDX-License-Identifier: MIT
   The explorer's arithmetic: re-adds the cube under the chosen filters and words the answer. Pure: no page, no
   network, no clock, so it runs in a browser and in node alike. It is the script twin of
   quantum_exposure/view.py, and tests/test_view.py runs the two side by side over a grid of filters.
   A model is {types, states, vb, shell, block, perday, c}; a cell of `c` is
   [type index, exposed 0|1, balance band, activity, addresses, outputs, satoshis]. */
var QX = (function () {
  function int(x) { return Math.floor(x + 0.5).toLocaleString('en-US'); }
  function fix1(x) { var t = Math.floor(x * 10 + 0.5); return Math.floor(t / 10).toLocaleString('en-US') + '.' + (t % 10); }
  function pct(a, b) { return b ? fix1(a / b * 100) + '%' : '0.0%'; }
  function span(days) {
    if (days >= 1) return fix1(days) + ' days';
    if (days * 24 >= 1) return fix1(days * 24) + ' hours';
    return int(days * 1440) + ' minutes';
  }
  function keep(c, f, m) {
    if (f.type !== '' && m.types[c[0]][0] !== f.type) return false;
    if (c[2] < f.band) return false;
    if (f.act === 'never') return c[3] === -1;
    if (f.act === 'active') return c[3] >= 0 && c[3] < f.years;
    if (f.act === 'inactive') return c[3] >= f.years;
    return true;
  }
  function sum(m, f) {
    var o = {supply: 0, addrs: 0, n: 0, exposed: 0, eaddrs: 0, en: 0, vb: 0, rows: []}, i, c, r;
    for (i = 0; i < m.types.length; i++) o.rows.push([0, 0, 0, 0]);
    for (i = 0; i < m.c.length; i++) {
      c = m.c[i]; if (!keep(c, f, m)) continue;
      o.supply += c[6]; o.addrs += c[4]; o.n += c[5];
      r = o.rows[c[0]];
      if (c[1]) {
        o.exposed += c[6]; o.eaddrs += c[4]; o.en += c[5];
        o.vb += c[5] * m.vb[c[0]] + (m.types[c[0]][0] === 'multisig' ? c[5] : c[4]) * m.shell;
        r[c[3] === -1 ? 0 : (c[3] >= f.years ? 1 : 2)] += c[6];
      } else r[3] += c[6];
    }
    return o;
  }
  function view(m, f) {
    var o = sum(m, f), all = sum(m, {type: '', band: 0, act: 'all', years: 1}), blocks = o.vb / m.block, days = blocks / m.perday;
    var v = {
      supply: int(o.supply / 1e8) + ' BTC',
      supplySub: o.addrs.toLocaleString('en-US') + ' addresses \u00b7 ' + o.n.toLocaleString('en-US') + ' unspent outputs',
      exposed: int(o.exposed / 1e8) + ' BTC',
      exposedSub: pct(o.exposed, o.supply) + ' of the matching supply \u00b7 ' + pct(o.exposed, all.exposed) + ' of all key-exposed bitcoin',
      eaddrs: o.eaddrs.toLocaleString('en-US'),
      eaddrsSub: pct(o.eaddrs, all.eaddrs) + ' of all exposed addresses \u00b7 ' + o.en.toLocaleString('en-US') + ' outputs',
      blocks: blocks >= 1 ? int(blocks) : (blocks > 0 ? 'under 1' : '0'),
      blocksSub: span(days) + ' of full blocks \u00b7 ' + span(days * 4) + ' at a quarter of every block',
      rows: []
    }, top = 0, i, k, r, t, e;
    for (i = 0; i < o.rows.length; i++) { r = o.rows[i]; t = r[0] + r[1] + r[2] + r[3]; if (t > top) top = t; }
    for (i = 0; i < o.rows.length; i++) {
      r = o.rows[i]; t = r[0] + r[1] + r[2] + r[3]; e = r[0] + r[1] + r[2];
      var row = {w: [], tips: [], num: int(t / 1e8) + ' BTC', pct: t > 0 ? ' \u00b7 ' + pct(e, t) + ' exposed' : ''};
      for (k = 0; k < 4; k++) {
        row.w.push(top ? r[k] / top * 100 : 0);
        row.tips.push(m.types[i][1] + '\n' + m.states[k][0] + '\n' + int(r[k] / 1e8) + ' BTC\n' + pct(r[k], t) + ' of this script type under the filters');
      }
      v.rows.push(row);
    }
    return v;
  }
  return {view: view};
})();
if (typeof module !== 'undefined') module.exports = QX;
