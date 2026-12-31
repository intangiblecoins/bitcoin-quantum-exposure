# Data, column by column

Every file is plain ASCII. Times are UTC. Amounts named `_btc` are bitcoin to eight places; amounts named `sat` are
whole satoshis. `data/SHA256SUMS` has the checksum of each file and `data/manifest.json` their extent.
[METHOD.md](METHOD.md) defines every term used here.

## `data/weekly_scans.csv`

One row per scan: the unspent set as of one block.

| Column | Meaning |
|---|---|
| `height` | The block the scan is as of. |
| `block_time_utc` | That block's time. |
| `as_of_exact` | `true` when the scan is exactly the unspent set as of `height`. `false` on nine scans (blocks 969,861 to 978,088) that may include the block or two that arrived while they ran. |
| `supply_btc` | The unspent supply: every unspent output except OP_RETURN, with bare-multisig value attributed to each of its keys. |
| `addresses` | Addresses with an unspent output, including bare-multisig key slots and one pseudo-address per type for outputs without an address. |
| `unaddressed_btc` | The part of the supply in outputs the dataset gives no address. Never exposed. |
| `exposed_btc` | The headline: bitcoin in outputs behind a visible key. |
| `exposed_addresses` | Addresses with an exposed balance. |
| `exposed_addresses_min_0001` | Of those, the ones with at least 0.001 BTC exposed. |
| `exposed_whole_balance_btc`, `exposed_whole_balance_addresses` | The whole-balance convention: the entire balance of every address that has an exposed balance or has ever spent. |
| `p2pk_btc`, `p2tr_btc`, `multisig_btc`, `keyhash_btc`, `scripthash_btc` | Exposed bitcoin by cause. They sum to `exposed_btc`. Key hash is P2PKH and P2WPKH together; script hash is P2SH and P2WSH together; both count only addresses that have spent. |
| `p2pk_addresses` and the other four `_addresses` | Addresses with a balance of that cause. An address with two causes is in both, so these do not sum to `exposed_addresses`. |
| `never_btc`, `inactive_btc`, `active_btc` | Exposed bitcoin on addresses that have never spent, that last spent more than 365 days before, and that spent within 365 days. They sum to `exposed_btc`. |
| `never_addresses`, `inactive_addresses`, `active_addresses` | The addresses of each tier. They sum to `exposed_addresses`. |
| `ge1_btc`, `ge10_btc`, `ge100_btc`, `ge1000_btc` | Exposed bitcoin on addresses with at least 1, 10, 100 and 1,000 BTC exposed. Nested, not disjoint. |
| `ge1_addresses` and the other three | The addresses of each tier. |

## `data/cube_<height>.csv`

The unspent set at one block, cut four ways. One row per cell that is not empty.

| Column | Meaning |
|---|---|
| `stype` | Script type: `p2pk`, `p2pkh`, `p2sh`, `p2wpkh`, `p2wsh`, `p2tr`, `multisig` (bare), `other`. |
| `exposed` | `true` when the outputs of the cell sit behind a visible key. `p2pk`, `p2tr` and `multisig` are always `true`; `other` is always `false`; the four hashed types are `true` exactly when the address has spent. |
| `band` | Balance band of the holding address: 0 under 1 BTC, 1 from 1 to 10, 2 from 10 to 100, 3 from 100 to 1,000, 4 for 1,000 BTC or more. The balance is the address's exposed balance when it has one, otherwise its whole balance. |
| `act` | `-1` when the address has never spent; otherwise whole 365-day years since its last spend, as of the block's time, with 10 meaning ten or more. A spend exactly 365 days before is 0. |
| `addrs` | Addresses, each counted once, in the cell of its leading type (P2PK, then P2TR, bare multisig, script hash, key hash, other). For `multisig` these are key slots, not holders. |
| `n` | Unspent outputs holding value. A bare-multisig output is counted once. |
| `sat` | Their value. Bare-multisig value is attributed to each key of the output, so `multisig` cells sum above the outputs' true value. |

Sums over cells give any filtered figure. For example, exposed bitcoin on addresses of 1 BTC or more that have not
spent for five years is the sum of `sat` over `exposed = true`, `band >= 1`, `act >= 5`.

## `data/output_exposure_daily.csv.gz`

Unspent outputs by class and key exposure, at the last block of each UTC day and at each scan since the newest
rebuild of the history. Eight rows per block, always in the same order.

| Column | Meaning |
|---|---|
| `date` | The UTC day. |
| `height` | The block the row is as of: for a `history` row, the highest block timed before the next midnight. |
| `block_time_utc` | That block's time. |
| `cls` | `p2pk`, `p2tr`, `multisig`, `keyhash` (P2PKH and P2WPKH), `scripthash` (P2SH and P2WSH) or `other`. |
| `exposed` | Whether the key is visible as of `height`. The eight states are: `p2pk`, `p2tr` and `multisig` exposed; `keyhash` and `scripthash` each exposed and not; `other` not. A state with nothing in it has a row of zeros. |
| `n` | Unspent outputs holding value in that state at the end of the block. |
| `sat` | Their value, each output once (bare multisig is not attributed to each key here). |
| `source` | `history`: from the daily history build, one row set per day. `scan`: from a scan's own output count at its block. |

The history rows end at block 980,948 (December 20, 2026), the block the history was last built as of. Later
blocks are present only where a scan ran.

## `data/input_sizes_978754.json`

The measurement behind the block-space model: every input of 48 blocks sampled between blocks 974,800 and 978,748.

| Key | Meaning |
|---|---|
| `tip`, `heights` | The node's tip when it ran, and the blocks read. |
| `inputs`, `transactions` | How many of each were sized (coinbases excluded). |
| `by_type` | Per output type as the node names it: count, mean, median and the 10th and 90th percentiles of virtual bytes per input. |
| `by_kind` | The same per finer kind: Taproot by key path and script path, P2PKH by key form, script hash by what the spend revealed. |
| `tx_overhead_vb` | Virtual bytes of a transaction outside its inputs and outputs. |
