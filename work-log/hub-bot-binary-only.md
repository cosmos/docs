## 2026-12-06

- Taught the Hub docs bot binary-only releases and their later disclosure, after gaia v29.2.0 reached mainnet at the 2026-11-30 halt with no proposal and no source, and its docs had to be written by hand (#378)
- detect-upgrade.py now also reports the gaia version the nodes run (node_info), agreed by two operators like every other answer
- upgrade-bot.py: proposals count only while live (voting, or passed with the plan still scheduled or applied); PRs for a release no live proposal names are closed. One release PR (hub-docs/release-<tag>) covers a release mainnet already runs and a published patch, written by the release reader instead of a number swap. A tag without go.mod is binary-only and versions.json records it. A disclosure PR (hub-docs/disclosure-<tag>) follows when that tag gains source
- release-reader.py takes --kind (upgrade, release, disclosure), --tier (latest, next) and --base (last release with source), gathers go.mod, source state and published advisory links (no advisory text), and adds binary-only or source-back instructions to the prompt
- versions.json records binaryOnly v29.2.0, so the bot opens the disclosure PR once the v29.2.0 source is published
- Checked: 42 unit tests pass; --plan against mainnet reports v29.2.0 still has no source; with versions.json set back to v29.1.0 the plan opens hub-docs/release-v29.2.0 as binary-only with a freeze, the PR that was written by hand on 2026-12-01; gather() on v29.2.0 finds no source and uses v29.1.0 as the base
