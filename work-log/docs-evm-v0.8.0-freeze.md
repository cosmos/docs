## 2026-12-15

- Froze Cosmos EVM v0.8.0: archived the previous `latest` as `evm/v0.7.0`, promoted `next` to `latest` labeled v0.8.0, and added the v0.7.0 entry to the EVM dropdown in `docs.json`
- Regenerated the `next` changelog from the v0.8.0 tag, and pointed its migration link at the docs migration guide instead of a path in the cosmos/evm repo
- Fixed the same repo-relative migration links in the regenerated v0.7.0 changelog: v0.6 to v0.7 now links to the archived docs guide, and v0.7.4 to v0.7.5 links to the guide on cosmos/evm `release/v0.7.x`
- Repointed three mempool concept links from `release/v0.7.x` to `release/v0.8.x`; the anchored lines match at v0.8.0
- Added the v0.8.0 migration guide to the Latest Migrations group in `docs.json`, because the freeze script copied the old Latest nav instead of the `next` nav
- Set `nextDev` in `versions.json` to v0.9.0
- Restored the `UnderlyingDenom = "ustake"` constant in the gas converter migration guide (`latest` and `next`); the fee checks and `GetAccount` examples reference it, and only the v0.7.0 copy defined it. Restored `slices.Clone` on the precompile blocklist append in the same guide, so the example does not write into `AvailableStaticPrecompiles`
