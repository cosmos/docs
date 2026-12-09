# ml-dsa-ibc-warning

## 2026-12-07

- Added `snippets/ml-dsa-ibc-warning.mdx`, a shared warning not to add `ml_dsa_65` to `pub_key_types` on chains that use IBC, and used it on the SDK ML-DSA pages, the v0.55 upgrade guide and release page, and the EVM accounts page (latest and next).
- Rewrote "IBC considerations" in post-quantum-keys: upgrading counterparties to CometBFT v0.40 is not enough, since relayers (Hermes), the Solidity Tendermint light client and the proof API cannot handle ML-DSA, and client updates grow large. Removed the guidance that existing chains should add `ml_dsa_65` and rotate.
- Added a one-line note next to `pub_key_types` in the CometBFT genesis spec, data structures spec and Using CometBFT (latest and next), on the SDK rotation guides, and on the EVM IBC module page. Archived versions (cometbft v0.38) left unchanged per repo rules.

## 2026-12-08

- Gave the two short variants the imperative and the consequence. Both now open
  with "Do not add `ml_dsa_65`" and say what breaks, and the Data_structures
  table cell gained a link to IBC considerations.
- A reword of the shared snippet to "so packet flow stops and the counterparty's
  light client expires" was tried and reverted. Expiry only follows if the
  trusting period lapses without the param being reverted, so it drew an
  unhedged conclusion from a hedged premise. The snippet keeps "causing IBC to
  halt", and every variant sits at that same claim level.

## 2026-12-09

- Synced the "IBC considerations" bullets between `latest` and `next`. A
  suggestion applied on review landed on a different bullet in each file,
  because `next` carries one extra frontmatter line, and `next` lost the
  Solidity light client bullet as a result.
- Dropped the claim that a 1.3 MB client update is larger than the default
  transaction size limit. CometBFT's default `max_tx_bytes` is 4194304, and
  v0.40 raised it specifically to carry ML-DSA signatures, so the claim said
  the opposite of what shipped.
- Said "without IBC connections" in the v0.55 release notes, so the sentence
  about migrating one validator at a time does not read as advice directly
  above the warning.
- Pointed the five ML-DSA links that cross from cometbft/next and evm/next at
  sdk/latest. Cross-product links in this repo go to latest whatever version
  the page itself is: 44 of the 45 that predate this work do.
