# Other people's work in this repository

The code here is mine and is under the MIT license in `LICENSE`. The data and the documents are under Creative
Commons Attribution 4.0 (`LICENSE-DATA`). No file of anyone else's is copied here.

## The BigQuery public Bitcoin dataset

- Source: `bigquery-public-data.crypto_bitcoin`, published through Google Cloud's public datasets program and
  built with the open-source Bitcoin ETL tools of the Blockchain ETL project.
- What is used: every figure in `data/` except `input_sizes_978754.json` is an aggregate computed from its
  `outputs`, `inputs`, `blocks` and `transactions`. No row of the dataset is redistributed, only counts and sums.

## Bitcoin Core

- `data/input_sizes_978754.json` is measured from blocks served by a Bitcoin Core node, and the script type names
  in it are Bitcoin Core's.

## Wicked, quantum exposure dashboard

- Source: the quantum exposure page at wickedsmartbitcoin.com, by Wicked ([@w-s-bitcoin](https://github.com/w-s-bitcoin)).
- What is used: no code and no data. The explorer's choice of filters (balance, spend activity, six script types)
  and the question of how many blocks a migration would take follow that page's example.

## Project Eleven

- The whole-balance convention in `exposed_whole_balance_btc` (count the entire balance of every exposed address)
  is the one I understand Project Eleven's published tally of exposed bitcoin to use. It is included so the two
  can be compared. No code and no data of theirs is used.
