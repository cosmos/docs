## 2026-12-07

- Added the Cosmos EVM v0.7.x to v0.8.0 migration guide to latest and next, and registered it at the top of the EVM Migrations group in `docs.json`

## 2026-12-15

- Refreshed the guide against the released v0.8.0 (`release/v0.8.x` `docs/migrations/v0.7.x_to_v0.8.0.md`): ibc-go v11.3.0 on `github.com/cosmos/ibc-go/v11`, Go 1.26.12, ibc-go store table, precisebank balance step, and the v0.7 and v0.6 upgrade system tests. Removed the resolved `[NEEDS CHECKING]` markers
- Dropped the `latest/` copy and its `docs.json` entry; the freeze script copies the page from `next/` to `latest/` at the v0.8.0 freeze
- Removed the release family wording, retired by the supported versions page
