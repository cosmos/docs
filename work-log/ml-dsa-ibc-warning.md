# ml-dsa-ibc-warning

## 2026-12-07

- Added `snippets/ml-dsa-ibc-warning.mdx`, a shared warning not to add `ml_dsa_65` to `pub_key_types` on chains that use IBC, and used it on the SDK ML-DSA pages, the v0.55 upgrade guide and release page, and the EVM accounts page (latest and next).
- Rewrote "IBC considerations" in post-quantum-keys: upgrading counterparties to CometBFT v0.40 is not enough, since relayers (Hermes), the Solidity Tendermint light client and the proof API cannot handle ML-DSA, and client updates grow large. Removed the guidance that existing chains should add `ml_dsa_65` and rotate.
- Added a one-line note next to `pub_key_types` in the CometBFT genesis spec, data structures spec and Using CometBFT (latest and next), on the SDK rotation guides, and on the EVM IBC module page. Archived versions (cometbft v0.38) left unchanged per repo rules.

## 2026-12-08

- Reworded all three variants so each states the damage, not just the rule. The
  shared snippet now ends "so packet flow stops and the counterparty's light
  client expires" instead of "causing IBC to halt".
- The two short variants were the real gap: they carried neither the imperative
  nor the consequence. Both now open with "Do not add `ml_dsa_65`" and name the
  failure, and the Data_structures table cell gained a link to IBC
  considerations.
- Said whose light client breaks. It is the counterparty's, not the enabling
  chain's, which the earlier wording left ambiguous.
