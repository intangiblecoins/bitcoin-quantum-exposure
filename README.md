# Bitcoin quantum exposure

How much bitcoin sits behind a public key that is already on chain, measured from public data, with the code that
measures it, the results, and a verifier.

A quantum computer able to run Shor's algorithm could derive a private key from its public key. A coin is exposed to
that only if its public key is visible. Some output types carry the key in the output itself. The rest hide it
behind a hash until the address spends for the first time. This repository counts both kinds over the whole unspent
set: how much bitcoin, how many addresses, how many outputs, by script type, by the balance of the holding address
and by how long ago it last spent. It also works out how much block space it would take to move the exposed coins.

Nothing here says who holds any coin, and no address is listed.

| | |
|---|---|
| As of | block 981,866 (2026-12-27 15:55 UTC) |
| Unspent supply | 20,130,850 BTC |
| Behind a visible key | 5,453,573 BTC, 27.1% of the supply |
| Counting the whole balance of every exposed address | 5,453,612 BTC |
| Exposed addresses | 18,841,371, of which 3,110,478 hold 0.001 BTC or more |
| Unspent outputs holding value | 160,891,503, of which 97,550,865 (60.6%) carry a visible key |
| Block space to move every exposed output | 8,642 full blocks, 60.0 days of nothing else |

All dates and times in this repository are UTC. This is version 1.0; [CHANGELOG.md](CHANGELOG.md) says what changed.
A page that draws these results is at https://btcpro.at/quantum, and [explorer/index.html](explorer/index.html) is a
self-contained copy of its explorer that opens from a file.

## The exposed supply at block 981,866

By how the key came to be visible:

| Cause | Exposed |
|---|---|
| P2PK: the key is the output | 1,694,269 BTC |
| Taproot (P2TR): the output is a key | 165,278 BTC |
| Bare multisig: the keys are in the output | 146 BTC |
| Key hash (P2PKH, P2WPKH) on an address that has spent | 2,375,895 BTC |
| Script hash (P2SH, P2WSH) on an address that has spent | 1,217,984 BTC |

By what the holding address has done:

| Activity | Exposed |
|---|---|
| The address has never spent (so the key is in the output itself) | 1,819,657 BTC |
| Last spent more than one year before the block | 1,270,921 BTC |
| Spent within the year before the block | 2,362,995 BTC |

By size: 146,296 exposed addresses hold 1 BTC or more, and together they hold 5,298,562 BTC, 97.2% of the exposed
supply. Moving only those would take 760 full blocks (5.3 days).

The exposed supply is not steady. Over the 36 scans since block 951,143 (May 2026) it peaked at 7,228,563 BTC at
block 978,088 and has fallen since, almost all of it in key-hash and script-hash coins on addresses that had spent
before. `data/weekly_scans.csv` has every scan.

## Download

| File | What it is |
|---|---|
| [`data/weekly_scans.csv`](data/weekly_scans.csv) | One row per scan, 36 scans from block 951,143 to block 981,866: supply, exposed bitcoin and addresses on both conventions, and the breakdowns by cause, activity and balance. |
| [`data/cube_981866.csv`](data/cube_981866.csv) | The cube at block 981,866: 278 cells of script type x key exposed x balance band x years since the address last spent, each with addresses, outputs and satoshis. Every filtered figure on the explorer is a sum of these cells. |
| [`data/output_exposure_daily.csv.gz`](data/output_exposure_daily.csv.gz) | Unspent outputs and their value by class and key exposure at the last block of every UTC day since January 3, 2009: 6,556 days, 52,456 rows. |
| [`data/input_sizes_978754.json`](data/input_sizes_978754.json) | The measured size of spending each output type (381,782 inputs in 48 blocks), behind the block-space figures. |
| [`explorer/index.html`](explorer/index.html) | The explorer: four filters over the cube, in one file with no network access. |

Column by column: [DATA.md](DATA.md). Definitions, checks and limits: [METHOD.md](METHOD.md).

## What counts as exposed

- **The key is in the output:** P2PK, P2TR and bare multisig. These are exposed from the block that creates them,
  whatever the address has done.
- **The key is behind a hash:** P2PKH, P2WPKH, P2SH and P2WSH. These are exposed once the address holding them has
  been spent from at least once, because spending shows the key (or the script and its keys). Every coin still on
  that address, and every coin sent to it later, then sits behind a known key.
- **Everything else** (nonstandard scripts, unknown witness programs, outputs without an address) is counted in
  the supply and never as exposed. OP_RETURN outputs are not in the supply at all.

The headline counts only the outputs behind a visible key. The second figure counts the whole balance of every
exposed address. The two differ by 39 BTC at this block.

## Check it

```
python3 verify.py
```

runs offline with the standard library and checks, among other things, that the cube re-adds to its scan to the
satoshi, that no scan counts more unspent bitcoin than had been issued at its block, that the daily series equals
the scans wherever both exist at one block, that the explorer page is the cube, and that every figure in this file
is the figure the data gives. With `node` installed it also runs the explorer's script against its Python twin over
640 filter combinations.

## Run it yourself

The measurements come from BigQuery's public dataset `bigquery-public-data.crypto_bitcoin`. Running them needs a
Google Cloud project of your own, which is billed for the queries, and `pip install google-cloud-bigquery`.

```
# what it would cost; runs nothing
python3 -m quantum_exposure.scan --project MY_PROJECT --dataset scratch --dry-run

# the scan as of the dataset's newest block: writes out/scan_<height>.json and out/cube_<height>.csv
python3 -m quantum_exposure.scan --project MY_PROJECT --dataset scratch --out out/

# the daily history of unspent outputs: one build, then the levels
python3 -m quantum_exposure.history --project MY_PROJECT --dataset scratch build
python3 -m quantum_exposure.history --project MY_PROJECT --dataset scratch levels --out out/output_exposure_daily.csv.gz

# the SQL against the definition applied output by output, with fifteen wrong versions that must fail
python3 -m quantum_exposure.history --project MY_PROJECT --dataset scratch selftest
```

Measured at block 981,866, a scan reads 1.24 TiB to build its two scratch tables and 0.48 TiB to aggregate them,
about $10.75 at the on-demand rate of $6.25 per TiB. The history build reads 0.97 TiB, about $6. The self-test
costs a fraction of a cent. The scratch tables expire after seven days unless you say otherwise.

A scan refuses to write anything when the dataset is not whole. That is not a formality: from July to mid-September
2026 the public dataset was missing 2,119 blocks, and every figure computed from it in that window overstated the
unspent and the exposed supply. [METHOD.md](METHOD.md) has the guards.

The block-space constants can be measured again from any Bitcoin Core node with `rest=1`, without credentials:

```
python3 tools/input_sizes.py --node http://127.0.0.1:8332
```

## Layout

| Path | |
|---|---|
| `quantum_exposure/cube.py` | Every definition: script types, balance bands, the activity bucket, the block-space model, and the checks a cube must pass. No database, no network, no clock. |
| `quantum_exposure/scan.py` | The scan in BigQuery: guards, two builds, seven aggregations, the cube. |
| `quantum_exposure/history.py` | The daily history of unspent outputs, and its self-test. |
| `quantum_exposure/view.py`, `explorer/qx.js` | The explorer's arithmetic, twice: Python for the first paint, script for the filters. |
| `tools/build_explorer.py` | Writes `explorer/index.html` from a cube. |
| `tools/input_sizes.py` | Measures the virtual bytes of spending each output type from a node. |
| `tests/`, `verify.py` | Unit tests, and the offline check of everything published here. |

## Limits

- **A lower bound on exposure by address reuse across types.** One key used under several address types counts as
  several addresses. A key shown by spending one of them exposes the others, and that is not counted.
- **Hashed coins beside a key-in-output balance.** Where one address string holds both a key-in-output balance and
  key-hash or script-hash coins, the hashed coins are not in the headline until that address spends. The
  whole-balance figure counts them.
- **Script hash.** A spend from a script-hash address shows the whole script, and with it every key the script
  names. A script that names key hashes instead of keys shows less. The figures treat every coin on a spent-from
  script-hash address as exposed.
- **Off-chain exposure is invisible.** A key shared with a counterparty, a wallet provider or a signing protocol
  is exposed without any trace on chain. A key in the mempool is exposed while its spend waits.
- **Block space is a floor.** It assumes today's signature sizes, one transaction per address and nothing else in
  the block. Post-quantum signatures are several times larger.
- **No attribution.** The data says nothing about who holds exposed coins or whether anyone still can spend them.

## License

The code is under the MIT license ([LICENSE](LICENSE)). The data and the documents are under Creative Commons
Attribution 4.0 ([LICENSE-DATA](LICENSE-DATA)). [THIRD_PARTY.md](THIRD_PARTY.md) names the public dataset and the
other people's work this builds on.
