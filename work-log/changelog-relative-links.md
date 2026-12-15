## 2026-12-15

- manage-changelogs.js now rewrites repo-relative links in upstream changelogs (e.g. `docs/migrations/...`) to absolute GitHub URLs at the fetched ref, so a freeze no longer emits links that 404 on the docs site; added `manage-changelogs.test.js` fixtures
