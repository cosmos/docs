"""Unit tests for the Hub docs scripts. No chain, binary, or network needed.

    python3 -m unittest discover -s scripts/hub -p 'test_*.py' -v
"""

import importlib.util
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rc = load("release_check", "release-check.py")
bot = load("upgrade_bot", "upgrade-bot.py")
detect = load("detect_upgrade", "detect-upgrade.py")
reader = load("release_reader", "release-reader.py")


class FakeTree:
    """A command tree without a binary: {path tuple: (subcommands, flags, runnable, aliases)}."""

    GLOBAL = {"--home", "--node", "--output", "-o", "--chain-id", "--help", "-h"}

    def __init__(self, spec):
        self.spec = spec

    def node(self, path):
        subs, flags, runnable, aliases = self.spec[tuple(path)]
        n = rc.Node(list(path))
        n.subcommands = {s: s for s in subs}
        n.flags = set(flags) | self.GLOBAL
        n.runnable = runnable
        n.aliases = set(aliases)
        return n

    def child(self, node, token):
        return rc.Tree.child(self, node, token)

    def hidden(self, path):
        return tuple(path) in self.spec


TREE = FakeTree({
    (): (["query", "tx", "config", "version"], [], False, []),
    ("query",): (["gov", "bank"], [], False, ["q"]),
    ("query", "gov"): (["proposal", "params"], [], False, []),
    ("query", "gov", "proposal"): ([], ["--height"], True, []),
    ("query", "gov", "params"): ([], [], True, []),
    ("query", "bank"): (["balances"], [], False, []),
    ("query", "bank", "balances"): ([], ["--denom"], True, []),
    ("tx",): (["bank"], ["--from", "--gas", "--gas-prices", "--gas-adjustment"], False, []),
    ("tx", "bank"): (["send"], [], False, []),
    ("tx", "bank", "send"): ([], ["--from", "--gas", "--gas-prices", "--gas-adjustment", "--fees"], True, []),
    ("config",): (["set"], [], False, []),
    ("config", "set"): ([], ["-s", "--skip-validate"], True, []),
    ("version",): ([], ["--long"], True, []),
})


class ReleaseCheckParsing(unittest.TestCase):
    PAGE = """---
title: x
---

Text with `gaiad tx gone` inline, which is not checked.

```bash
gaiad q gov proposal 12 --output json | jq .status
gaiad tx bank send a b 1uatom \\
  --from mykey --gas auto --gas-prices 0.005uatom
# gaiad comments are skipped
VER=$(gaiad version)
```

```json
{"not": "gaiad shell"}
```

  ```shell
  cosmovisor run version --long
  ```
"""

    def calls(self):
        out = []
        for start, lang, body in rc.code_blocks(self.PAGE):
            if lang in rc.SHELL_LANGS:
                for lineno, line in rc.logical_lines(body, start):
                    out += [(lineno, c) for c in rc.invocations(line)]
        return out

    def test_finds_shell_commands_only(self):
        calls = [c for _, c in self.calls()]
        self.assertIn(["q", "gov", "proposal", "12", "--output", "json"], calls)
        self.assertIn(["version"], calls)
        self.assertIn(["version", "--long"], calls)
        self.assertEqual(len(calls), 4)

    def test_joins_continuations_and_keeps_first_line(self):
        lines = {tuple(c[:3]): n for n, c in self.calls()}
        self.assertEqual(lines[("tx", "bank", "send")], 9)

    def test_accepts_valid_commands(self):
        for _, call in self.calls():
            self.assertEqual(rc.check_call(TREE, call), [], call)

    def test_alias_resolves(self):
        self.assertEqual(rc.check_call(TREE, ["q", "bank", "balances", "cosmos1x", "--denom", "uatom"]), [])

    def test_unknown_subcommand(self):
        self.assertEqual(rc.check_call(TREE, ["q", "params", "subspace", "x"]),
                         ["unknown command `gaiad query params`"])

    def test_unknown_flag(self):
        self.assertEqual(rc.check_call(TREE, ["tx", "bank", "send", "a", "b", "1uatom", "--memo", "x"]),
                         ["`gaiad tx bank send` has no flag `--memo`"])

    def test_short_flag_and_flag_value(self):
        self.assertEqual(rc.check_call(TREE, ["config", "set", "config", "k", "v", "-s"]), [])
        self.assertEqual(rc.check_call(TREE, ["q", "gov", "params", "--output=json"]), [])

    def test_placeholder_arguments_pass(self):
        self.assertEqual(rc.check_call(TREE, ["q", "gov", "proposal", "<id>"]), [])

    def test_gaiad_only_in_command_position(self):
        self.assertEqual(rc.invocations("journalctl -u gaiad -f"), [])
        self.assertEqual(rc.invocations("sudo systemctl restart gaiad"), [])
        self.assertEqual(rc.invocations("sudo -u gaia DAEMON_HOME=/x gaiad status"), [["status"]])
        self.assertEqual(rc.invocations("sudo -u gaia gaiad status"), [["status"]])
        self.assertEqual(rc.invocations("HOME=/x ./build/gaiad version"), [["version"]])

    def test_docker_entrypoint(self):
        line = "docker run --rm -v /a:/a --entrypoint gaiad ghcr.io/cosmos/gaia:v1 version --long"
        self.assertEqual(rc.invocations(line), [["version", "--long"]])
        self.assertEqual(rc.invocations("docker run -d -p 1:1 ghcr.io/cosmos/gaia:v1 --home /a"), [])

    def test_hidden_command(self):
        tree = FakeTree({**TREE.spec, ("completion",): ([], ["--zsh"], True, [])})
        self.assertEqual(rc.check_call(tree, ["completion", "--zsh"]), [])

    def test_inline_spans_outside_fences(self):
        text = "---\ntitle: x\n---\nRun `gaiad status` or `sudo -u gaia gaiad version`.\n```bash\n`gaiad skip`\n```\nNot `gaiadx` or `curl gaiad`.\n"
        self.assertEqual(list(rc.inline_commands(text)), [(4, "gaiad status"), (4, "sudo -u gaia gaiad version")])

    def test_takes_args(self):
        self.assertTrue(rc.takes_args("gaiad q bank balances [address] [flags]", 3))
        self.assertFalse(rc.takes_args("gaiad query [flags]", 1))
        self.assertFalse(rc.takes_args("gaiad query [command]", 1))

    def test_allow_rules(self):
        rules = [{"file": "a/b.mdx", "contains": "gaiad query provider", "problem": "unknown command"}]
        line = "The `gaiad query provider` command is gone."
        self.assertTrue(rc.allowed(rules, "a/b.mdx", line, "unknown command `gaiad query provider`"))
        self.assertFalse(rc.allowed(rules, "a/c.mdx", line, "unknown command `gaiad query provider`"))
        self.assertFalse(rc.allowed(rules, "a/b.mdx", line, "`gaiad query provider` has no flag `--x`"))

    def test_stamps(self):
        text = '<HubVerified date="1" />\n<HubVerified gaia="v29.0.1" reviewed date="2" />'
        self.assertEqual(rc.stamps(text, "v28.3.1"), ["v28.3.1", "v29.0.1"])


class BotDecisions(unittest.TestCase):
    def upgrade(self, **kw):
        base = {"proposal_id": 1, "status": "PASSED", "plan_name": "v30.0.0", "plan_height": 100,
                "release": "v30.0.0", "applied_height": 0, "binaries": {}}
        base.update(kw)
        return base

    def test_version_order(self):
        self.assertTrue(bot.newer("v29.0.1", "v29.0.0"))
        self.assertTrue(bot.newer("v29.1.0", "v29.1.0-rc0"))
        self.assertFalse(bot.newer("v29.0.0", "v29.0.1"))
        self.assertFalse(bot.newer("Latest", "v29.0.1"))

    def test_picks_newer_passed_or_voting(self):
        state = {"upgrades": [self.upgrade(status="REJECTED", release="v31.0.0"),
                              self.upgrade(status="VOTING_PERIOD", release="v30.0.0")]}
        self.assertEqual(bot.pick_upgrade(state, "v29.0.1")["release"], "v30.0.0")

    def test_ignores_older_and_deposit_period(self):
        state = {"upgrades": [self.upgrade(status="DEPOSIT_PERIOD", release="v31.0.0"),
                              self.upgrade(release="v29.0.0")]}
        self.assertIsNone(bot.pick_upgrade(state, "v29.0.1"))

    def test_plan_name_used_when_no_binaries(self):
        state = {"current_plan": {"name": "v30.0.0"}, "upgrades": [self.upgrade(release=None, plan_name="v30.0.0")]}
        self.assertEqual(bot.pick_upgrade(state, "v29.0.1")["release"], "v30.0.0")

    def test_passed_but_replaced_or_cancelled_is_not_live(self):
        u = self.upgrade(plan_name="v29.2.0", release="v29.2.0")
        self.assertIsNone(bot.pick_upgrade({"current_plan": None, "upgrades": [u]}, "v29.1.0"))
        self.assertIsNone(bot.pick_upgrade({"current_plan": {"name": "other"}, "upgrades": [u]}, "v29.1.0"))
        self.assertEqual(bot.pick_upgrade({"current_plan": {"name": "v29.2.0"}, "upgrades": [u]}, "v29.1.0")["release"], "v29.2.0")
        self.assertTrue(bot.is_live(self.upgrade(applied_height=5), {"current_plan": None}))


class ReleasesWithoutProposal(unittest.TestCase):
    def upgrade(self, **kw):
        base = {"proposal_id": 1, "status": "VOTING_PERIOD", "plan_name": "v30.0.0", "plan_height": 100,
                "release": "v30.0.0", "applied_height": 0, "binaries": {}}
        base.update(kw)
        return base

    def rel(self, tag, pre=False):
        return {"tagName": tag, "isPrerelease": pre}

    def test_chain_runs_a_newer_release(self):
        state = {"running": "v29.2.0", "current_plan": None, "upgrades": []}
        self.assertEqual(bot.pick_release(state, "v29.1.0", self.rel("v29.2.0")), ("v29.2.0", "chain"))

    def test_chain_release_named_by_a_live_proposal_waits_for_the_upgrade_flow(self):
        state = {"running": "v30.0.0", "current_plan": None, "upgrades": [self.upgrade()]}
        self.assertIsNone(bot.pick_release(state, "v29.2.0", self.rel("v30.0.0")))

    def test_removed_proposal_does_not_block(self):
        state = {"running": "v29.2.0", "current_plan": None,
                 "upgrades": [self.upgrade(status="PASSED", plan_name="v29.2.0", release="v29.2.0")]}
        self.assertEqual(bot.pick_release(state, "v29.1.0", None), ("v29.2.0", "chain"))

    def test_patch_before_the_chain_runs_it(self):
        state = {"running": "v29.2.0", "current_plan": None, "upgrades": []}
        self.assertEqual(bot.pick_release(state, "v29.2.0", self.rel("v29.2.1")), ("v29.2.1", "patch"))
        self.assertIsNone(bot.pick_release(state, "v29.2.0", self.rel("v29.3.0")))
        self.assertIsNone(bot.pick_release(state, "v29.2.0", self.rel("v29.2.1-rc0", pre=True)))
        self.assertIsNone(bot.pick_release(state, "v29.2.0", self.rel("v29.2.0")))

    def test_orphaned_bot_prs(self):
        state = {"current_plan": None, "upgrades": [self.upgrade(status="VOTING_PERIOD", plan_name="v30.0.0")]}
        prs = [{"headRefName": b} for b in ("hub-docs/v29.2.0", "hub-docs/content-v29.2.0", "hub-docs/notice-v29.2.0",
                                            "hub-docs/v30.0.0", "hub-docs/content-v30.0.0", "hub-docs/v29.1.0",
                                            "hub-docs/release-v29.2.0", "hub-docs/disclosure-v29.2.0", "other")]
        got = [p["headRefName"] for p in bot.orphaned(prs, state, "v29.1.0")]
        self.assertEqual(got, ["hub-docs/v29.2.0", "hub-docs/content-v29.2.0", "hub-docs/notice-v29.2.0"])


class HeadsUp(unittest.TestCase):
    def test_reads_the_section(self):
        body = "## Page changes\nx\n## Operator heads-up\n- `--x-crisis-skip-assert-invariants` removed: start scripts fail (PR 1)\n- old key\n## Discarded\ny\n"
        self.assertEqual(bot.heads_up_lines(body), ["- `--x-crisis-skip-assert-invariants` removed: start scripts fail (PR 1)", "- old key"])

    def test_nothing_or_missing(self):
        self.assertEqual(bot.heads_up_lines("## Operator heads-up\nNothing\n"), [])
        self.assertEqual(bot.heads_up_lines("## Operator heads-up\n- Nothing.\n## Next\n"), [])
        self.assertEqual(bot.heads_up_lines("## Page changes\nx\n"), [])
        self.assertEqual(bot.heads_up_lines(None), [])


class CurrentPr(unittest.TestCase):
    def pr(self, state, labels=(), body=""):
        return {"state": state, "labels": [{"name": l} for l in labels], "body": body}

    def test_skips_retry_closures(self):
        superseded = self.pr("CLOSED", ["hub-docs-superseded"])
        reader_failed = self.pr("CLOSED", body="x " + bot.READER_FAILED)
        by_hand = self.pr("CLOSED")
        self.assertIsNone(bot.current_pr([superseded, reader_failed]))
        self.assertIs(bot.current_pr([superseded, by_hand]), by_hand)
        opened = self.pr("OPEN")
        self.assertIs(bot.current_pr([opened, superseded]), opened)


class BinaryOnlyRecord(unittest.TestCase):
    def test_set_and_clear(self):
        root = Path(tempfile.mkdtemp())
        (root / "versions.json").write_text('{"products": {"hub": {"latestDisplayVersion": "v29.2.0"}}}')
        old = bot.REPO_ROOT
        bot.REPO_ROOT = root
        try:
            self.assertIsNone(bot.docs_binary_only())
            bot.set_binary_only("v29.2.0")
            self.assertEqual(bot.docs_binary_only(), "v29.2.0")
            bot.set_binary_only(None)
            self.assertIsNone(bot.docs_binary_only())
            self.assertIn("latestDisplayVersion", (root / "versions.json").read_text())
        finally:
            bot.REPO_ROOT = old

    def test_approval_needs_a_code_owner(self):
        owners = {"danbryan", "qx-nico"}
        pr = {"reviews": [{"author": {"login": "someone"}, "state": "APPROVED"}]}
        self.assertFalse(bot.approved(pr, owners))
        pr["reviews"].append({"author": {"login": "qx-nico"}, "state": "APPROVED"})
        self.assertTrue(bot.approved(pr, owners))
        pr["reviews"].append({"author": {"login": "DanBryan"}, "state": "CHANGES_REQUESTED"})
        self.assertFalse(bot.approved(pr, owners))


class Detector(unittest.TestCase):
    def ep(self, operator, value, fresh=True):
        return {"operator": operator, "fresh": fresh, "x": value}

    def test_two_operators_must_agree(self):
        self.assertEqual(detect.agreed([self.ep("a", 1), self.ep("b", 1)], "x"), (True, 1))
        self.assertEqual(detect.agreed([self.ep("a", 1), self.ep("b", 2)], "x"), (False, None))

    def test_same_operator_counts_once(self):
        self.assertEqual(detect.agreed([self.ep("a", 1), self.ep("a", 1)], "x"), (False, None))

    def test_stale_endpoint_has_no_vote(self):
        self.assertEqual(detect.agreed([self.ep("a", 1), self.ep("b", 1, fresh=False)], "x"), (False, None))

    def test_release_tag_from_binaries(self):
        bins = {"linux/amd64": "https://github.com/cosmos/gaia/releases/download/v29.1.0-rc0/gaiad-v29.1.0-rc0-linux-amd64?checksum=sha256:ab"}
        self.assertEqual(detect.release_tag(bins), "v29.1.0-rc0")


class ReleaseReader(unittest.TestCase):
    def swap(self, text, skip=()):
        root = Path(tempfile.mkdtemp())
        (root / "page.mdx").write_text(text)
        (root / "history.mdx").write_text("v29.0.1 history\n")
        changed = reader.swap_version("v29.0.1", "v29.1.0", root=root, skip=["history.mdx", *skip])
        return (root / "page.mdx").read_text(), changed, (root / "history.mdx").read_text()

    def test_swaps_the_release_number(self):
        text, changed, history = self.swap("Run v29.0.1.\nGet gaiad-v29.0.1-linux-amd64 from blob/v29.0.1/x.\n")
        self.assertEqual(text, "Run v29.1.0.\nGet gaiad-v29.1.0-linux-amd64 from blob/v29.1.0/x.\n")
        self.assertEqual([(c[0], c[1]) for c in changed], [("page.mdx", 1), ("page.mdx", 2)])
        self.assertEqual(history, "v29.0.1 history\n")

    def test_leaves_stamps_and_other_versions(self):
        text, changed, _ = self.swap('<HubVerified version="v29.0.1" />\nv29.0.1-rc0 and v29.0.10 and sdk0.v29.0.1\n')
        self.assertEqual(changed, [])
        self.assertIn('version="v29.0.1"', text)

    def test_changelog_between(self):
        log = "# Changelog\n\n## v29.1.0\nnew\n\n## v29.0.2\nmid\n\n## v29.0.1\nold\n\n## v29.0.0\nolder\n"
        got = reader.changelog_between(log, "v29.0.1", "v29.1.0")
        self.assertIn("new", got)
        self.assertIn("mid", got)
        self.assertNotIn("old", got)

    def test_diff_keeps_operator_facing_files(self):
        files = [
            {"filename": "go.mod", "status": "modified", "additions": 2, "deletions": 2, "patch": "MOD"},
            {"filename": "app/app_test.go", "status": "added", "additions": 9, "deletions": 0, "patch": "TEST"},
            {"filename": "contrib/images/Dockerfile", "status": "modified", "additions": 1, "deletions": 1, "patch": "DOCKER"},
            {"filename": "x/big.go", "status": "modified", "additions": 1, "deletions": 1, "patch": "B" * 50},
        ]
        listed, patches = reader.trimmed_diff(files, limit=20)
        self.assertEqual(len(listed.splitlines()), 4)
        self.assertIn("MOD", patches)
        self.assertIn("DOCKER", patches)
        self.assertNotIn("TEST", patches)
        self.assertIn("x/big.go\n(patch left out", patches)

    def test_prompt_for_binary_only_and_disclosure(self):
        upgrade = reader.build_prompt("upgrade", "v29.0.1", "v29.1.0", "/s", ["next"], "v29.0.1", True, True)
        self.assertEqual(upgrade, reader.PROMPT.format(old="v29.0.1", new="v29.1.0", src="/s"))
        halt = reader.build_prompt("release", "v29.1.0", "v29.2.0", "/s", ["next"], "v29.1.0", False, True)
        self.assertIn("binary-only security release", halt)
        self.assertIn("component table on v29.1.0", halt)
        self.assertNotIn("Take the binary-only notes", halt)
        patch = reader.build_prompt("release", "v29.2.0", "v29.2.1", "/s", ["latest", "next"], "v29.2.0", True, False)
        self.assertIn("hub/latest/ and hub/next/ hold the same pages", patch)
        self.assertIn("Take the binary-only notes", patch)
        moved = reader.build_prompt("disclosure", "v29.2.0", "v29.2.0", "/s", ["latest", "next"], "v29.1.0", True, True)
        self.assertIn("now holds the source", moved)
        self.assertIn("Take the binary-only notes", moved)
        self.assertIn("between v29.1.0 and v29.2.0", moved)

    def test_running_version_from_node_info(self):
        old = detect.get
        try:
            for raw, want in (("v29.2.0", "v29.2.0"), ("29.2.0", "v29.2.0"), ("", None), ("abc", None)):
                detect.get = lambda base, path, raw=raw: {"application_version": {"version": raw}}
                self.assertEqual(detect.running_version("x"), want)
            def boom(base, path):
                raise OSError("down")
            detect.get = boom
            self.assertIsNone(detect.running_version("x"))
        finally:
            detect.get = old

    def test_claude_gets_no_other_credentials(self):
        self.assertIn("GH_TOKEN", reader.WITHHELD)
        self.assertIn("PAGERDUTY_ROUTING_KEY", reader.WITHHELD)


class ReaderToken(unittest.TestCase):
    class Alerts:
        def __init__(self):
            self.sent = []

        def trigger(self, key, summary, details=None):
            self.sent.append(("trigger", key))

        def resolve(self, key):
            self.sent.append(("resolve", key))

    def check(self, issued):
        old = dict(bot.CONFIG)
        bot.CONFIG.update({"reader_token_issued": issued, "reader_token_warn_days": 30})
        alerts = self.Alerts()
        try:
            bot.reader_token_alert(alerts)
        finally:
            bot.CONFIG.clear()
            bot.CONFIG.update(old)
        return alerts.sent

    def test_warns_before_the_year_is_up(self):
        issued = (bot.NOW - bot.timedelta(days=340)).strftime("%Y-%m-%d")
        self.assertEqual(self.check(issued), [("trigger", "hub-docs-reader-token")])

    def test_quiet_when_fresh(self):
        self.assertEqual(self.check(bot.NOW.strftime("%Y-%m-%d")), [("resolve", "hub-docs-reader-token")])


class CheckedStamp(unittest.TestCase):
    def test_adds_and_replaces(self):
        text = 'a\n<HubVerified date="1" />\n<HubVerified reviewed gaia="v29.0.1" date="2" checked="v1.0.0" checkedOn="x" />\n'
        out = bot.stamp_checked(text, "v29.1.0", "2026-11-18")
        self.assertEqual(out, 'a\n<HubVerified date="1" checked="v29.1.0" checkedOn="2026-11-18" />\n'
                              '<HubVerified reviewed gaia="v29.0.1" date="2" checked="v29.1.0" checkedOn="2026-11-18" />\n')
        self.assertEqual(bot.stamp_checked(out, "v29.1.0", "2026-11-18"), out)
        self.assertEqual(rc.stamps(out, "v28.3.1"), ["v28.3.1", "v29.0.1"])


class SignedCommits(unittest.TestCase):
    def test_tree_entries(self):
        files = {"hub/next/a.mdx": b"text\n", "hub/img.png": b"\xff\xd8\x00"}
        status = "M\0hub/next/a.mdx\0D\0hub/old.mdx\0A\0hub/img.png\0"
        entries, binary = bot.tree_entries(status, read=files.__getitem__)
        self.assertEqual(entries[0], {"path": "hub/next/a.mdx", "mode": "100644", "type": "blob", "content": "text\n"})
        self.assertEqual(entries[1], {"path": "hub/old.mdx", "mode": "100644", "type": "blob", "sha": None})
        self.assertEqual([b[0] for b in binary], ["hub/img.png"])


if __name__ == "__main__":
    unittest.main()
