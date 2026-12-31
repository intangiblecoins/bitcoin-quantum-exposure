# Method

Everything below is what the code in this repository does. Where a number is quoted it is in the data, and
`verify.py` checks it.

## 1. Source

BigQuery's public dataset `bigquery-public-data.crypto_bitcoin`: its `outputs` and `inputs` views for the
measurements, and its `blocks` and `transactions` tables for the completeness guards. Nothing else is read. No
address label, no clustering and no off-chain information enters any figure.

## 2. The unspent set as of one block

A scan is the unspent set as of one block h, the dataset's newest when the scan starts:

- an output counts when it was created at or before h and no input at or before h spends it;
- OP_RETURN outputs (`nulldata`) are dropped: they cannot be spent and a node does not keep them;
- every other output counts toward the supply, including outputs the dataset gives no address. Those are kept
  under a pseudo-address per type. Dropping them, which a plain `UNNEST(addresses)` does without saying so, loses
  about 2,627 BTC that a node counts;
- a bare-multisig output lists several keys. Its value is attributed to each of them, so the supply here sits
  above the true value of those outputs, by about 96 BTC at block 981,866. Its output count is taken once.

Two scratch tables hold the result per address: balances split by script type with the output counts behind them,
and the number of spending transactions with the first and last spend time. Every figure is an aggregation of
their join.

The dataset also keeps the genesis coinbase and the two early coinbases that later duplicates overwrote (150 BTC),
which a node's UTXO set does not hold. With the bare-multisig attribution, a whole dataset sits about 250 BTC
above a node at the same height.

## 3. Exposed

An address is the unit, because that is where a key becomes visible.

- **Key in the output.** P2PK, P2TR and bare multisig balances are exposed whatever the address has done.
- **Key behind a hash.** Key-hash (P2PKH, P2WPKH) and script-hash (P2SH, P2WSH) balances are exposed when the
  address has been a spending input at least once at or before h.
- **Other.** Nonstandard outputs, unknown witness programs and outputs without an address are never exposed.

The **exposed balance** of an address is the sum of its balances that pass these tests. The headline is the sum of
exposed balances. A second figure, on the whole-balance convention, counts the entire balance of any address that
has an exposed balance or has ever spent. The two differ only by hashed-type coins on an address string that also
holds a key-in-output balance and has never spent.

The dataset types an output but does not tell P2PKH from P2WPKH inside "key hash", or P2SH from P2WSH inside
"script hash", once balances are summed per address. The cube tells them apart by the address itself: a key-hash
balance on a base58 address is P2PKH and on a bech32 address is P2WPKH, and likewise for script hash. A scan
counts the balances that fit neither form and refuses to write a cube unless that count is zero.

## 4. Breakdowns

- **Cause:** exposed bitcoin by P2PK, Taproot, bare multisig, key hash on a spent-from address, script hash on a
  spent-from address. The five sum to the headline.
- **Activity:** exposed bitcoin on addresses that have never spent (only key-in-output types can be here), that
  last spent more than 365 days before block h's time, and that spent within those 365 days. The three sum to the
  headline. "Now" is the time of block h, not the wall clock, so a scan is a function of its block alone.
- **Balance tiers:** exposed addresses, and their exposed bitcoin, at 1, 10, 100 and 1,000 BTC or more of exposed
  balance. The tiers nest.
- **Addresses above dust:** the count of exposed addresses with at least 0.001 BTC exposed. The raw count is
  inflated by bare-multisig key slots and by dust.

## 5. The cube

One more aggregation of the same join: script type (eight) x exposed (yes or no) x balance band (five) x activity
(never, or whole 365-day years since the last spend from 0 to 10, with ten or more together). Each cell has
addresses, outputs holding value, and satoshis.

- The balance band of an address is set by its exposed balance when it has one, otherwise by its whole balance.
  That makes "exposed addresses of 1 BTC or more" in the cube equal the scan's own balance tier.
- An address is counted once, in the cell of its leading type: P2PK, then P2TR, then bare multisig, then script
  hash, then key hash, then other. Its outputs and satoshis are counted under each type it holds.
- A spend exactly 365 days before the block is still year 0.

A scan writes a cube only if the cube is well formed (no exposed cell of a type that cannot be exposed, no hidden
cell of a type that always is, no exposed hashed-type cell on addresses that never spent, and so on) and re-adds to
the scan's own figures: supply, exposed supply, exposed addresses, the five causes, the four balance tiers and the
never-spent tier, within two satoshis (the scan's figures pass through floating point; the cube's sums are exact).

`quantum_exposure/cube.py` holds every one of these definitions, and the BigQuery statement is built from its
constants. The explorer and the verifier read the same module.

## 6. Unspent outputs over time

The scan counts outputs at one block. `quantum_exposure/history.py` counts them at the end of every UTC day since
2009, on the same definition applied at each past block:

- a key-in-output output is exposed from the block that creates it;
- a hashed-type output is exposed from the first block in which its address has been spent from, and never before
  the output exists;
- outputs that hold no value are not counted, and a bare-multisig output counts once.

An output created at block c and spent at block s is in the set at the end of block h when c <= h < s. One
statement turns every output's life into changes per block (created; flipped to exposed; spent), and each level
is a running sum of those changes. The day's block is the highest block whose time is before the next midnight,
as a running maximum, because block times can step back and heights cannot.

The self-test builds a chain of twenty outputs and eight spends as tables, applies the definition output by output
in Python, and requires the statement to agree at every block. It then runs eleven wrong versions of the
statement (an address's first spend ignored, exposure before the output exists, an unbounded read, zero-value or
OP_RETURN outputs counted, and others) and four wrong versions of the scan's own output count, and requires each
to disagree.

## 7. Guards

The public dataset is not always whole. From July to mid-September 2026 it was missing 2,119 blocks. A missing
block's inputs are missing too, so the coins that block spent look unspent. Scans over the hole counted up to a
million bitcoin more than had been issued, and the exposed figure rose with it. A missing block adds about 470 BTC
of phantom supply.

A scan therefore refuses to write anything unless:

1. the `blocks` table holds every height from 0 to its tip exactly once;
2. every block of the last 120 days has exactly as many rows in `transactions` as its header's transaction count;
3. when you give it your own node's `gettxoutsetinfo` total and height, the unspent supply is not more than 1,000
   BTC above that total, adjusted by the subsidy for the blocks between the two heights.

Checks 1 and 2 run before the paid build. Check 3 needs a node and is skipped, with a warning, without one. The
offline verifier applies a form of check 3 that needs no node: no published scan may count more unspent bitcoin
than the subsidy schedule had issued at its block, plus 300 BTC for the attribution in section 2.

## 8. Block space

How many full blocks it would take to move a set of outputs to new outputs, if nothing else used the block:

- each output is one input at the mean size measured for its type. The measurement
  (`data/input_sizes_978754.json`) sized every input of 48 blocks sampled evenly between blocks 974,800 and
  978,748: 381,782 inputs. Non-witness bytes count four weight units and witness bytes one. Taproot uses the
  key-path mean. P2PK, bare multisig and other had too few spends to measure and use the standard layout;
- each address adds one transaction: 10.5 virtual bytes of overhead and one new 43-vbyte output. A bare-multisig
  output is its own transaction;
- a block holds 1,000,000 virtual bytes and 144 blocks are expected a day.

| Type | Virtual bytes per input |
|---|---|
| P2PK | 114.0 |
| P2PKH | 147.75 |
| P2SH | 109.66 |
| P2WPKH | 67.75 |
| P2WSH | 102.43 |
| P2TR | 57.55 |
| Bare multisig | 115.0 |
| Other | 148.0 |

These are floors. A post-quantum signature is several times the size of today's, ordinary payments need the same
space, a holder may move in more than one transaction, and the first transaction from a never-spent hashed address
is not a migration of an exposed coin at all.

## 9. What was checked, and how

- **The statements.** Every statement in `scan.py` and `history.py` was compared, token for token, with the code
  that produced the newest scan and the daily history, and is equal. Section 10 says how earlier scans were built.
- **The history statement** against the definition, at every block of a synthetic chain, with mutants (section 6).
- **The scan's Python** end to end on the stored scan at block 981,866: it reproduces `data/cube_981866.csv` byte
  for byte, and refuses when three satoshis are moved in one cell or one output's value is dropped.
- **Two independent paths at one block.** The daily history (changes per block, summed) and the scan (the unspent
  set, aggregated) are different statements. At blocks 980,948 and 981,866 both exist, and they agree on the
  exposed bitcoin of P2PK, Taproot, key hash and script hash and on the supply outside bare multisig.
- **A full node.** At block 980,948 the output counts by class were compared with an independent index built from
  a Bitcoin Core node. Script hash was equal output for output. Key hash and Taproot each differed by one output,
  and P2PK by the 150 BTC the dataset keeps plus compressed-key P2PK outputs. Every difference was traced to that
  index's older script typing, and for one output of each kind the node's own type agreed with the dataset. Bare
  multisig and other are not comparable class by class between the two parsers.
- **The explorer's two implementations** agree over 640 filter combinations on a hand-made cube and on the
  published one.

## 10. Known imprecision in the data

- **Nine scans are not exactly as of their block.** The scans at blocks 969,861 to 978,088 were built before the
  builds were bounded to the recorded height, so each may include the block or two that arrived while it ran.
  `as_of_exact` is `false` on those rows. Scans after them are bounded. Scans before them were rebuilt in December
  2026 as of exact blocks, by a variant of the two builds that files each output under the blocks at which it is
  unspent; that variant was required to reproduce a regular scan's scratch tables row for row before it was used.
- **"Now" in the activity tiers of `weekly_scans.csv`.** Scans made as they happened, through block 981,866, split
  inactive from active by the time the scan ran, a few minutes after its block. The cube, the rebuilt scans and
  the code here use the block's own time. At block 981,866 the two splits differ by 31 addresses and 3.35 BTC;
  their sum, and the never-spent tier, are the same.
- **Scan days.** Scans are roughly weekly with a few extra. They are not a regular series; use the block.
- **Figures in BTC** in `weekly_scans.csv` are doubles of exact satoshi sums, printed to eight places. The cube and
  the output series are exact integers.
