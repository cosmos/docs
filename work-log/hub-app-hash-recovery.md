## 2026-12-01

- Added "Recover from an app hash error" (hub/latest/upgrade/app-hash-recovery, synced to next) under Upgrade a node, from a recovery guide written for one release and generalized to any upgrade
- Pointed the app hash paragraph on Upgrade a node at the new page
- Tested rollback, a restart without rollback, a second rollback, a leftover halt-height and unjail on a local two-validator devnet (gaia v29.1.0)
- Made the snapshot and state sync restore explicit (reset, fresh signing state backup), from review. Confirmed on the devnet that state sync skips a node with existing blocks

## 2026-12-03

- Moved the step regression note from Upgrade a node to the rollback section of Recover from an app hash error, where operators see the log line
- Fixed the jail check to read `jailed_until` from the signing info, and added the remote signer case for the signing-info query
- Added `step regression` to the log filter in the rollback start step, so the line the note describes shows up
