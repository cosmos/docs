#!/usr/bin/env python3
"""Keep the Hub docs on the version mainnet runs.

Runs on a schedule. Every run reads the chain, the bot's pull requests and
versions.json again, so nothing is remembered between runs and a missed run
only delays the next step.

For a software upgrade proposal whose release is newer than the docs:

- opens a publish PR as soon as the proposal is on chain. The PR is the
  existing freeze (scripts/versioning) run on current main: next/ becomes
  latest/, and the outgoing latest/ is archived. It is regenerated whenever
  main moves, so it always publishes what next/ holds.
- runs scripts/hub/release-check.py on the PR against the release binary
  named in the proposal, and records the result as a commit status.
- opens a content PR that brings hub/next/ up to the release: the release
  number, and what scripts/hub/release-reader.py finds in the gaia release
  notes, changelog and code diff. A person reviews that PR.
- opens a notice PR once the proposal passes, adding the upcoming upgrade
  box to the Hub pages.
- merges each PR only when a Hub code owner has approved it, the release
  check passes, and (for the publish PR) the chain has applied the upgrade,
  as agreed by two independent endpoints.

Without a proposal, a release reaches the docs two ways: a patch of the
version the docs show (operators swap the binary), or a release mainnet
already runs after a halt. For either it opens one PR that brings
hub/latest/ and hub/next/ to the release with the release reader, and
merges it once approved.

A binary-only release (its tag holds no source, as with a security fix under
embargo) gets pages that say so, and versions.json records it. When the
source is published later, on the same tag or a new one, the bot opens a PR
that takes the binary-only notes out again.

It closes its own PRs for a release that no live proposal names any more
(the proposal was rejected, removed or replaced).

It alerts when the publish PR is not ready 24 and 8 hours before the
estimated upgrade time, when the upgrade is applied but the PR cannot merge,
when the site does not show the new version an hour after merging, and when
the chain endpoints stop agreeing.

    python3 scripts/hub/upgrade-bot.py                 # mode from bot-config.json
    python3 scripts/hub/upgrade-bot.py --plan          # print what it would do, change nothing
    python3 scripts/hub/upgrade-bot.py --network testnet --plan

In dry-run mode (set in bot-config.json) it opens and updates PRs and
writes alerts to the run summary, but never merges and never pages.
"""

import argparse
import base64
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
CONFIG = json.loads((HERE / "bot-config.json").read_text())
MARKER = "<!-- hub-docs-bot -->"
GAIA = "cosmos/gaia"
STATUS_CONTEXT = "hub-release-check"
READER_FAILED = "<!-- hub-docs-reader-failed -->"
HEADS_UP_MARKER = "<!-- hub-docs-heads-up -->"
PAGERDUTY_URL = "https://events.pagerduty.com/v2/enqueue"
NOW = datetime.now(timezone.utc)


def load_detector():
    return load_script("detect_upgrade", "detect-upgrade.py")


def load_script(name, filename):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def run(args, check=True, capture=True, env=None, cwd=REPO_ROOT):
    proc = subprocess.run(args, cwd=str(cwd), text=True, capture_output=capture,
                          env=dict(os.environ, **(env or {})))
    if check and proc.returncode != 0:
        raise RuntimeError(f"{' '.join(args)} failed:\n{proc.stdout}\n{proc.stderr}")
    return proc


def gh_json(args):
    return json.loads(run(["gh", *args]).stdout or "null")


def version_tuple(v):
    m = re.match(r"^v(\d+)\.(\d+)\.(\d+)(?:-(rc|alpha|beta)\.?(\d+))?$", v or "")
    if not m:
        return None
    pre = (0, int(m.group(5) or 0)) if m.group(4) else (1, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), *pre)


def newer(a, b):
    ta, tb = version_tuple(a), version_tuple(b)
    return bool(ta and tb and ta > tb)


def parse_time(value):
    return datetime.strptime(value[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)


class Log:
    """Collects what happened for the job summary."""

    def __init__(self):
        self.lines = []

    def __call__(self, msg):
        print(msg, flush=True)
        self.lines.append(msg)

    def write_summary(self):
        path = os.environ.get("GITHUB_STEP_SUMMARY")
        if path:
            with open(path, "a") as fh:
                fh.write("## Hub docs bot\n\n" + "\n".join(f"- {l}" for l in self.lines) + "\n")


log = Log()


class Alerts:
    """PagerDuty Events API v2. Every alert has a stable dedup key, so a
    condition that stays true across runs stays one incident, and the run
    that sees it clear resolves it."""

    def __init__(self, live):
        self.live = live
        self.key = os.environ.get("PAGERDUTY_ROUTING_KEY", "")

    def _send(self, action, dedup, summary=None, details=None):
        if not self.live or not self.key:
            if action == "trigger":
                log(f"ALERT ({'not sent, dry run' if not self.live else 'not sent, no PAGERDUTY_ROUTING_KEY'}): {summary}")
                print(f"::warning::{summary}")
            return
        body = {"routing_key": self.key, "event_action": action, "dedup_key": dedup}
        if action == "trigger":
            body["payload"] = {
                "summary": summary[:1000], "source": "cosmos/docs hub-upgrade-docs",
                "severity": "warning", "custom_details": details or {},
            }
            body["links"] = [{"href": os.environ.get("RUN_URL", "https://github.com/cosmos/docs/actions"), "text": "Workflow run"}]
        req = urllib.request.Request(PAGERDUTY_URL, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=15).read()
        except Exception as exc:
            print(f"::error::PagerDuty {action} failed: {exc}")
        if action == "trigger":
            log(f"ALERT sent: {summary}")

    def trigger(self, dedup, summary, details=None):
        self._send("trigger", dedup, summary, details)

    def resolve(self, dedup):
        self._send("resolve", dedup)


# ---------------------------------------------------------------------------
# Repository state
# ---------------------------------------------------------------------------

def repo_name():
    return os.environ.get("GITHUB_REPOSITORY") or gh_json(["repo", "view", "--json", "nameWithOwner"])["nameWithOwner"]


def docs_version():
    return json.loads((REPO_ROOT / "versions.json").read_text())["products"]["hub"]["latestDisplayVersion"]


def docs_binary_only():
    """The release versions.json records as binary-only, or None."""
    return json.loads((REPO_ROOT / "versions.json").read_text())["products"]["hub"].get("binaryOnly")


def set_binary_only(release):
    """Record (or with None, clear) that the docs describe a binary-only release."""
    path = REPO_ROOT / "versions.json"
    data = json.loads(path.read_text())
    hub = data["products"]["hub"]
    if release:
        hub["binaryOnly"] = release
    else:
        hub.pop("binaryOnly", None)
    path.write_text(json.dumps(data, indent=2) + "\n")


def has_source(tag):
    """True when the gaia tag holds the source, False for a binary-only
    release whose tag holds only a README and license, None when the tag
    does not exist or GitHub could not say."""
    if run(["gh", "api", f"repos/{GAIA}/git/ref/tags/{tag}", "--silent"], check=False).returncode != 0:
        return None
    got = run(["gh", "api", f"repos/{GAIA}/contents/go.mod?ref={tag}", "--silent"], check=False)
    if got.returncode == 0:
        return True
    return False if "404" in got.stderr or "Not Found" in got.stderr else None


def public_release(tag):
    """The GitHub release for a tag, or None when there is no public one."""
    proc = run(["gh", "release", "view", tag, "-R", GAIA, "--json", "tagName,isPrerelease,isDraft,publishedAt"], check=False)
    return json.loads(proc.stdout) if proc.returncode == 0 else None


def last_source_release(before):
    """The newest published, non-prerelease gaia release older than before
    whose tag holds the source."""
    tags = [r["tagName"] for r in gh_json(["release", "list", "-R", GAIA, "--limit", "40", "--exclude-pre-releases",
                                           "--exclude-drafts", "--json", "tagName"])]
    for tag in sorted((t for t in tags if version_tuple(t) and newer(before, t)), key=version_tuple, reverse=True):
        if has_source(tag):
            return tag
    return None


def hub_owners():
    for line in (REPO_ROOT / ".github" / "CODEOWNERS").read_text().splitlines():
        parts = line.split()
        if parts and parts[0] == CONFIG["owners_path"]:
            return {p.lstrip("@").lower() for p in parts[1:]}
    return set()


def find_pr(branch):
    prs = gh_json(["pr", "list", "--head", branch, "--state", "all", "--json",
                   "number,state,mergedAt,createdAt,headRefOid,mergeable,reviews,url,title,body,labels"])
    return current_pr(prs or [])


def current_pr(prs):
    """The PR a branch's flow should act on, newest first. A closed PR does
    not count when the bot closed it because its proposal stopped being live
    (the release can come back), or when it was closed after a failed release
    reader run (closing it asks for another try)."""
    for pr in prs:
        if pr["state"] == "CLOSED" and (any(l["name"] == CONFIG["superseded_label"] for l in pr.get("labels", []))
                                        or READER_FAILED in (pr.get("body") or "")):
            continue
        return pr
    return None


def approved(pr, owners):
    latest = {}
    for review in pr.get("reviews", []):
        latest[review["author"]["login"].lower()] = review["state"]
    if any(latest.get(o) == "CHANGES_REQUESTED" for o in owners):
        return False
    return any(latest.get(o) == "APPROVED" for o in owners)


def commit_status(repo, sha):
    data = gh_json(["api", f"repos/{repo}/commits/{sha}/status"])
    for status in data.get("statuses", []):
        if status["context"] == STATUS_CONTEXT:
            return status["state"], status.get("description", "")
    return None, ""


def set_status(repo, sha, state, description):
    run(["gh", "api", f"repos/{repo}/statuses/{sha}", "-f", f"state={state}",
         "-f", f"context={STATUS_CONTEXT}", "-f", f"description={description[:140]}",
         "-f", f"target_url={os.environ.get('RUN_URL', '')}"])


def upsert_comment(repo, number, text, marker=MARKER):
    comments = gh_json(["api", f"repos/{repo}/issues/{number}/comments", "--paginate"])
    body = marker + "\n" + text
    for c in comments or []:
        if c["body"].startswith(marker):
            if c["body"] != body:
                run(["gh", "api", "-X", "PATCH", f"repos/{repo}/issues/comments/{c['id']}", "-f", f"body={body}"])
            return
    run(["gh", "api", f"repos/{repo}/issues/{number}/comments", "-f", f"body={body}"])


def ensure_label(repo, name=None, description="Opened by the Hub docs upgrade bot", color="6f42c1"):
    name = name or CONFIG["label"]
    labels = gh_json(["label", "list", "--json", "name", "--limit", "200"])
    if not any(l["name"] == name for l in labels):
        run(["gh", "label", "create", name, "--color", color, "--description", description])


def heads_up_lines(body):
    """The release reader's operator heads-up items from a PR description."""
    m = re.search(r"(?ms)^## Operator heads-up\s*\n(.*?)(?=^## |\Z)", body or "")
    if not m:
        return []
    lines = [l.strip() for l in m.group(1).splitlines() if l.strip()]
    return [] if not lines or re.match(r"^[-*]?\s*nothing\.?$", lines[0], re.I) else lines


def heads_up(ctx, pr):
    """Label a PR whose release can break what operators already run, and
    mention the people in heads_up_notify once, so someone tells operators
    before the pages change."""
    lines = heads_up_lines(pr.get("body"))
    name = CONFIG["heads_up_label"]
    if not lines or any(l["name"] == name for l in pr.get("labels", [])):
        return
    if not ctx["live"]:
        log(f"Dry run: would flag {pr['url']} for an operator heads-up ({len(lines)} items)")
        return
    ensure_label(ctx["repo"], name, "Release changes something operators already run", "d93f0b")
    run(["gh", "pr", "edit", str(pr["number"]), "--add-label", name])
    who = " ".join("@" + p for p in CONFIG["heads_up_notify"])
    upsert_comment(ctx["repo"], pr["number"],
                   f"{who} operator heads-up: the release reader found changes that can break scripts or setups "
                   f"operators already run. Consider telling operators before this PR merges.\n\n" + "\n".join(lines),
                   marker=HEADS_UP_MARKER)
    log(f"{pr['url']}: flagged for an operator heads-up ({len(lines)} items)")


# ---------------------------------------------------------------------------
# Building the branches
# ---------------------------------------------------------------------------

def start_branch(branch):
    run(["git", "fetch", "origin", "main"])
    run(["git", "checkout", "-B", branch, "origin/main"])


def tree_entries(status_z, read=None):
    """Git tree entries for the staged changes against main, from the output
    of `git diff --cached --name-status --no-renames -z origin/main`."""
    read = read or (lambda path: (REPO_ROOT / path).read_bytes())
    entries, binary = [], []
    fields = [f for f in status_z.split("\0") if f]
    for code, path in zip(fields[0::2], fields[1::2]):
        if code == "D":
            entries.append({"path": path, "mode": "100644", "type": "blob", "sha": None})
            continue
        mode = "100755" if os.access(REPO_ROOT / path, os.X_OK) else "100644"
        data = read(path)
        try:
            entries.append({"path": path, "mode": mode, "type": "blob", "content": data.decode("utf-8")})
        except UnicodeDecodeError:
            binary.append((path, mode, data))
    return entries, binary


def push_branch(branch, message):
    """Commit the working tree on top of main and point the branch at it.
    Returns the new commit, or None when there is nothing to commit.

    The commit is created through the GitHub API with no author given, so
    GitHub signs it as the workflow's bot. main requires signed commits, and
    a commit made with `git commit` on the runner is not signed."""
    run(["git", "add", "-A"])
    status = run(["git", "diff", "--cached", "--name-status", "--no-renames", "-z", "origin/main"]).stdout
    if not status:
        return None
    repo = repo_name()
    main_sha = run(["git", "rev-parse", "origin/main"]).stdout.strip()
    entries, binary = tree_entries(status)
    for path, mode, data in binary:
        blob = api_post(f"repos/{repo}/git/blobs", {"content": base64.b64encode(data).decode(), "encoding": "base64"})
        entries.append({"path": path, "mode": mode, "type": "blob", "sha": blob["sha"]})
    base_tree = run(["git", "rev-parse", "origin/main^{tree}"]).stdout.strip()
    tree = api_post(f"repos/{repo}/git/trees", {"base_tree": base_tree, "tree": entries})
    commit = api_post(f"repos/{repo}/git/commits", {"message": message, "tree": tree["sha"], "parents": [main_sha]})
    ref = f"repos/{repo}/git/refs/heads/{branch}"
    if run(["gh", "api", ref], check=False).returncode == 0:
        api_post(ref, {"sha": commit["sha"], "force": True}, method="PATCH")
    else:
        api_post(f"repos/{repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": commit["sha"]})
    return commit["sha"]


def pr_at(branch, sha, tries=12, wait=5):
    """The branch's PR once GitHub shows it at the commit just pushed. Right
    after a push the PR can still report its previous head."""
    pr = find_pr(branch)
    for _ in range(tries):
        if pr and pr["headRefOid"] == sha:
            return pr
        time.sleep(wait)
        pr = find_pr(branch)
    raise RuntimeError(f"{branch}: the PR did not move to {sha[:8]}")


def ensure_signed(repo, pr, branch):
    """Replace an unsigned head commit on one of the bot's open PRs with the
    same tree committed through the API, which GitHub signs. Returns the PR."""
    head = gh_json(["api", f"repos/{repo}/commits/{pr['headRefOid']}"])
    if head["commit"]["verification"]["verified"]:
        return pr
    commit = api_post(f"repos/{repo}/git/commits", {
        "message": head["commit"]["message"], "tree": head["commit"]["tree"]["sha"],
        "parents": [p["sha"] for p in head["parents"]]})
    api_post(f"repos/{repo}/git/refs/heads/{branch}", {"sha": commit["sha"], "force": True}, method="PATCH")
    log(f"{pr['url']}: replaced an unsigned commit with a signed one, same content")
    return pr_at(branch, commit["sha"])


def api_post(path, body, method="POST"):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
        json.dump(body, fh)
    try:
        return json.loads(run(["gh", "api", "-X", method, path, "--input", fh.name]).stdout)
    finally:
        os.unlink(fh.name)


def freeze(archive_version, release):
    env = {"NON_INTERACTIVE": "1", "SUBDIR": "hub", "ARCHIVE_VERSION": archive_version,
           "NEW_DISPLAY_VERSION": release}
    run(["node", "version-manager.js"], env=env, cwd=REPO_ROOT / "scripts" / "versioning")
    set_notice(None)
    stamp_latest(release)
    set_binary_only(release if has_source(release) is False else None)


def stamp_checked(text, release, day):
    """Record on each HubVerified stamp which release the release check
    covers. The stamp's own version stays: it says which release the page's
    commands were run on, and the check only reads names and flags."""
    def one(match):
        tag = re.sub(r'\s+checked(On)?="[^"]*"', "", match.group(0))
        return re.sub(r"\s*/?>$", f' checked="{release}" checkedOn="{day}" />', tag)
    return re.sub(r"<HubVerified\b[^>]*/?>", one, text)


def stamp_latest(release):
    for path in sorted((REPO_ROOT / "hub" / "latest").rglob("*.mdx")):
        text = path.read_text()
        fresh = stamp_checked(text, release, f"{NOW:%Y-%m-%d}")
        if fresh != text:
            path.write_text(fresh)


def set_notice(upgrade):
    path = REPO_ROOT / CONFIG["notice_snippet"]
    text = path.read_text()
    value = "null" if upgrade is None else json.dumps(upgrade)
    path.write_text(re.sub(r"const upgrade = .*?;\n", f"const upgrade = {value};\n", text, count=1))


def patch_version(old, new):
    """Move the current version string to a patch release in latest/ and next/.

    Lines with a HubVerified stamp keep the version they were run on, and the
    files in patch_skip_files (history pages) are left alone."""
    changed = []
    for tier in ("latest", "next"):
        for path in sorted((REPO_ROOT / "hub" / tier).rglob("*.mdx")):
            rel = str(path.relative_to(REPO_ROOT / "hub" / tier))
            if rel in CONFIG["patch_skip_files"]:
                continue
            lines = path.read_text().split("\n")
            out = [l if "HubVerified" in l else re.sub(rf"(?<![\w.]){re.escape(old)}(?![\w.-])", new, l) for l in lines]
            if out != lines:
                path.write_text("\n".join(out))
                changed.append(str(path.relative_to(REPO_ROOT)))
    set_display_version(new)
    return changed


def set_display_version(new):
    """Point versions.json, the docs.json Latest entry and the checked
    stamps in latest/ at a release, without a freeze."""
    registry = REPO_ROOT / "versions.json"
    data = json.loads(registry.read_text())
    data["products"]["hub"]["latestDisplayVersion"] = new
    registry.write_text(json.dumps(data, indent=2) + "\n")
    nav = REPO_ROOT / "docs.json"
    docs = json.loads(nav.read_text())
    for dropdown in docs["navigation"]["dropdowns"]:
        for entry in dropdown.get("versions", []):
            if entry.get("tag") == "Latest" and '"hub/latest/' in json.dumps(entry):
                entry["version"] = new
    nav.write_text(json.dumps(docs, indent=2) + "\n")
    stamp_latest(new)


# ---------------------------------------------------------------------------
# Release check against the release binary
# ---------------------------------------------------------------------------

def fetch_binary(url, sha256=None):
    """Download a gaiad binary and verify its checksum before it runs."""
    clean, _, query = url.partition("?")
    m = re.search(r"checksum=sha256:([0-9a-f]{64})", query)
    expected = sha256 or (m.group(1) if m else None)
    if not expected:
        raise RuntimeError(f"no sha256 for {clean}")
    dest = Path(tempfile.mkdtemp(prefix="gaiad-")) / "gaiad"
    with urllib.request.urlopen(clean, timeout=300) as resp, open(dest, "wb") as fh:
        fh.write(resp.read())
    digest = hashlib.sha256(dest.read_bytes()).hexdigest()
    if digest != expected:
        raise RuntimeError(f"checksum mismatch for {clean}: {digest} != {expected}")
    dest.chmod(0o755)
    return dest


def release_binary_url(tag):
    """The linux/amd64 asset and its checksum from a GitHub release."""
    base = f"https://github.com/cosmos/gaia/releases/download/{tag}"
    with urllib.request.urlopen(f"{base}/SHA256SUMS-{tag}.txt", timeout=60) as resp:
        sums = resp.read().decode()
    for line in sums.splitlines():
        digest, _, name = line.partition("  ")
        if name.strip() == f"gaiad-{tag}-linux-amd64":
            return f"{base}/{name.strip()}", digest
    raise RuntimeError(f"no linux-amd64 binary in the {tag} release")


def release_check(binary, tier):
    report = Path(tempfile.mkdtemp()) / "report.json"
    proc = run([sys.executable, str(HERE / "release-check.py"), "--gaiad", str(binary),
                "--version", tier, "--json", str(report)], check=False)
    data = json.loads(report.read_text()) if report.exists() else {"failures": [{"problem": proc.stdout[-500:] + proc.stderr[-500:]}]}
    return proc.returncode == 0, data


def check_pr(repo, pr, binary_source, tier="latest"):
    """Run the release check on the PR head once per commit."""
    state, desc = commit_status(repo, pr["headRefOid"])
    if state in ("success", "failure"):
        return state == "success", desc
    run(["git", "fetch", "origin", pr["headRefOid"]])
    run(["git", "checkout", "--detach", pr["headRefOid"]])
    try:
        binary = fetch_binary(*binary_source)
        ok, data = release_check(binary, tier)
    except Exception as exc:
        set_status(repo, pr["headRefOid"], "error", f"could not run: {exc}")
        return False, f"release check could not run: {exc}"
    fails = data.get("failures", [])
    desc = f"gaiad {data.get('gaiad', '?')}: {data.get('checked', 0)} commands, {len(fails)} failures"
    set_status(repo, pr["headRefOid"], "success" if ok else "failure", desc)
    lines = [f"Release check on `hub/{tier}` against gaiad `{data.get('gaiad', '?')}`: {data.get('checked', 0)} commands, {len(fails)} failures."]
    for f in fails[:50]:
        lines.append(f"- `{f.get('file', '')}:{f.get('line', '')}` {f.get('problem', '')}")
    if data.get("stale_stamps"):
        lines.append(f"\n{len(data['stale_stamps'])} pages still carry a HubVerified stamp for an older gaia version.")
    upsert_comment(repo, pr["number"], "\n".join(lines))
    return ok, desc


# ---------------------------------------------------------------------------
# The three flows
# ---------------------------------------------------------------------------

def proposal_release(u):
    return u.get("release") or (u["plan_name"] if version_tuple(u["plan_name"] or "") else None)


def is_live(u, state):
    """A proposal that can still upgrade the chain, or already did: in its
    voting period, or passed with its plan scheduled or applied. A passed
    proposal whose plan another one replaced or cancelled is not live."""
    if u["status"] == "VOTING_PERIOD":
        return True
    if u["status"] != "PASSED":
        return False
    plan = state.get("current_plan") or {}
    return bool(u.get("applied_height")) or plan.get("name") == u["plan_name"]


def live_releases(state):
    return {proposal_release(u) for u in state["upgrades"] if is_live(u, state)} - {None}


def pick_upgrade(state, current):
    for u in state["upgrades"]:
        if not is_live(u, state):
            continue
        release = proposal_release(u)
        if release and newer(release, current):
            return dict(u, release=release)
    return None


def pick_release(state, current, latest_release):
    """A release to bring the docs to without a proposal, as (tag, why).

    The chain comes first: when two endpoints agree mainnet runs a release
    newer than the docs and no live proposal names it, the chain already
    switched (a halt, or every operator swapped the binary). Otherwise a
    published patch of the version the docs show."""
    named = live_releases(state)
    running = state.get("running")
    if running and newer(running, current) and running not in named:
        return running, "chain"
    if latest_release and not latest_release.get("isPrerelease"):
        tag = latest_release["tagName"]
        cur, new = version_tuple(current), version_tuple(tag)
        if cur and new and new[:2] == cur[:2] and newer(tag, current) and tag not in named:
            return tag, "patch"
    return None


def orphaned(prs, state, current):
    """The bot's open upgrade PRs (publish, content, notice) for a release
    newer than the docs that no live proposal names."""
    named = live_releases(state)
    prefix = CONFIG["branch_prefix"]
    out = []
    for pr in prs:
        branch = pr["headRefName"]
        if not branch.startswith(prefix):
            continue
        release = re.sub(r"^(content|notice)-", "", branch[len(prefix):])
        if version_tuple(release) and newer(release, current) and release not in named:
            out.append(pr)
    return out


def publish_upgrade(ctx, u):
    repo, current, owners, alerts, live, plan = ctx["repo"], ctx["current"], ctx["owners"], ctx["alerts"], ctx["live"], ctx["plan"]
    release, height = u["release"], u["plan_height"]
    branch = CONFIG["branch_prefix"] + release
    key = f"hub-docs-{release}"
    log(f"Upgrade proposal {u['proposal_id']} ({u['status']}): {release} at height {height:,}, estimated {u.get('estimated_time') or 'reached'}, applied at {u['applied_height'] or 'not yet'}")
    if not version_tuple(current):
        alerts.trigger(f"{key}-setup", f"Hub docs show '{current}', not a release number, so the bot cannot freeze for {release}")
        return

    pr = find_pr(branch) if not plan else None
    if plan:
        log(f"PLAN: publish PR {branch}: freeze ARCHIVE_VERSION={current} NEW_DISPLAY_VERSION={release}")
        log(f"PLAN: content PR {CONFIG['branch_prefix']}content-{release}: release reader {current} -> {release}")
        if u["status"] == "PASSED" and not u["applied_height"]:
            log(f"PLAN: notice PR {CONFIG['branch_prefix']}notice-{release}")
        return
    if pr and pr["state"] == "MERGED":
        verify_live(ctx, release, pr)
        return
    if pr and pr["state"] == "CLOSED":
        log(f"{branch}: PR was closed by a person, leaving it alone")
        return

    content_open = publish_content(ctx, u)

    body = (
        f"Publishes the Hub docs for gaia `{release}` when mainnet applies upgrade `{u['plan_name']}` "
        f"(proposal {u['proposal_id']}, height {height:,}).\n\n"
        f"This PR is the docs freeze run on current `main`: `hub/next/` becomes `hub/latest/`, and `hub/latest/` "
        f"is archived as `hub/{current}/`. The bot regenerates it whenever `main` changes, so fixes go to "
        f"`hub/next/` in their own PRs, not here.\n\n"
        f"It merges itself when all of these hold:\n"
        f"- a Hub code owner approved it\n- the `{STATUS_CONTEXT}` status passes against the proposal's binary\n"
        f"- two independent endpoints report the upgrade applied on chain\n\n"
        f"Binaries in the proposal: {', '.join(u['binaries']) or 'none listed'}"
    )
    title = f"Hub: publish the gaia {release} docs at upgrade height {height:,}"

    # Regenerate when the PR is missing or main has moved under it.
    stale = pr is None
    if pr:
        main_sha = run(["git", "ls-remote", "origin", "refs/heads/main"]).stdout.split()[0]
        run(["git", "fetch", "origin", pr["headRefOid"]])
        parent = run(["git", "rev-parse", f"{pr['headRefOid']}^"]).stdout.strip()
        stale = parent != main_sha
    if stale:
        start_branch(branch)
        freeze(current, release)
        pushed = push_branch(branch, f"Hub: publish the gaia {release} docs\n\nFreeze of hub/next/ for upgrade {u['plan_name']} at height {height}.")
        if pr is None:
            ensure_label(repo)
            run(["gh", "pr", "create", "--base", "main", "--head", branch, "--title", title,
                 "--body", body, "--label", CONFIG["label"]])
            log(f"Opened the publish PR for {release}")
        else:
            log(f"Regenerated the publish PR for {release} on current main")
        pr = pr_at(branch, pushed) if pushed else find_pr(branch)

    pr = ensure_signed(repo, pr, branch)
    linux = u["binaries"].get("linux/amd64")
    source = (linux, None) if linux else release_binary_url(release)
    checked, desc = check_pr(repo, pr, source)
    is_approved = approved(pr, owners)
    mergeable = pr["mergeable"] != "CONFLICTING"
    ready = checked and is_approved and mergeable and not content_open
    reasons = [r for r, bad in (("no Hub code owner approval", not is_approved),
                                (f"the content PR {content_open} is not merged", bool(content_open)),
                                (f"release check: {desc}", not checked),
                                ("merge conflict", not mergeable)) if bad]
    log(f"{pr['url']}: {'ready' if ready else 'not ready: ' + '; '.join(reasons)}")

    if u["status"] == "PASSED" and not u["applied_height"]:
        publish_notice(ctx, u)

    if not u["applied_height"] and ready:
        u = watch_height(ctx, u)

    if not u["applied_height"]:
        eta = parse_time(u["estimated_time"]) if u.get("estimated_time") else None
        hours = (eta - NOW).total_seconds() / 3600 if eta else None
        due = [h for h in CONFIG["alert_hours_before"] if hours is not None and hours <= h]
        if due and not ready:
            alerts.trigger(f"{key}-not-ready",
                           f"Hub docs for {release} are not ready, upgrade in about {hours:.0f} hours: {'; '.join(reasons)}",
                           {"pr": pr["url"], "height": height})
        elif ready:
            alerts.resolve(f"{key}-not-ready")
        return

    if not ready:
        alerts.trigger(f"{key}-not-published",
                       f"Mainnet applied {u['plan_name']} at height {u['applied_height']:,} but the Hub docs PR cannot merge: {'; '.join(reasons)}",
                       {"pr": pr["url"]})
        return
    alerts.resolve(f"{key}-not-ready")
    if live:
        run(["gh", "pr", "merge", str(pr["number"]), "--squash", "--delete-branch"])
        log(f"Merged {pr['url']} after the upgrade applied at height {u['applied_height']:,}")
        alerts.resolve(f"{key}-not-published")
    else:
        upsert_comment(repo, pr["number"], f"Dry run: the upgrade applied at height {u['applied_height']:,} and this PR is ready. In live mode the bot would merge it now ({NOW:%Y-%m-%d %H:%M} UTC).")
        log("Dry run: would merge now")


def watch_height(ctx, u):
    """Near the upgrade, stay in this run and poll every 30 seconds.

    The schedule only fires every 10 minutes (often later), so without this
    the docs would switch up to half an hour after the chain did."""
    detector = load_detector()
    config = json.loads((HERE / "endpoints.json").read_text())
    deadline = datetime.now(timezone.utc) + timedelta(minutes=CONFIG["watch_minutes"] + 15)
    eta = parse_time(u["estimated_time"]) if u.get("estimated_time") else None
    if eta and eta - datetime.now(timezone.utc) > timedelta(minutes=CONFIG["watch_minutes"]):
        return u
    log(f"Upgrade {u['plan_name']} is under {CONFIG['watch_minutes']} minutes away: polling every 30 seconds")
    while datetime.now(timezone.utc) < deadline:
        state = detector.detect(CONFIG["network"], config)
        if state["agreed"]:
            for item in state["upgrades"]:
                if item["proposal_id"] == u["proposal_id"] and item["applied_height"]:
                    log(f"Chain applied {u['plan_name']} at height {item['applied_height']:,}")
                    return dict(u, applied_height=item["applied_height"])
        time.sleep(30)
    log("Stopped polling; the next scheduled run continues")
    return u


def read_release(current, u, kind="upgrade", tiers=("next",), base_tag=None):
    """Run the release reader on the working tree. Returns the reviewer
    summary and whether the release notes were read."""
    out = Path(tempfile.mkdtemp(prefix="hub-reader-"))
    (out / "upgrade.json").write_text(json.dumps(u))
    base = [sys.executable, str(HERE / "release-reader.py"), "--from", current, "--to", u["release"],
            "--kind", kind, "--summary", str(out / "summary.md")]
    for tier in tiers:
        base += ["--tier", tier]
    if base_tag:
        base += ["--base", base_tag]
    error = None
    if not (os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY")):
        error = "no CLAUDE_CODE_OAUTH_TOKEN or ANTHROPIC_API_KEY secret"
    else:
        try:
            run(["npm", "install", "--global", "--silent", CONFIG["reader_package"]])
            run([*base, "--upgrade", str(out / "upgrade.json")])
        except Exception as exc:
            error = str(exc)[-600:]
    if error:
        run(["git", "reset", "--hard", "origin/main"])
        run([*base, "--no-agent"])
    return (out / "summary.md").read_text(), error


def publish_content(ctx, u):
    """The PR a person reviews: hub/next/ brought up to the new release.
    Returns the PR's URL while it is still open, so publishing waits for it."""
    repo, current, owners, alerts, live = ctx["repo"], ctx["current"], ctx["owners"], ctx["alerts"], ctx["live"]
    release = u["release"]
    branch = f"{CONFIG['branch_prefix']}content-{release}"
    key = f"hub-docs-{release}-reader"
    pr = find_pr(branch)
    if pr and pr["state"] in ("MERGED", "CLOSED"):
        alerts.resolve(key)
        return None
    if pr is None:
        start_branch(branch)
        summary, error = read_release(current, u)
        title = f"Hub: update the upcoming docs for gaia {release}"
        intro = (f"Brings `hub/next/` up to gaia `{release}` ahead of upgrade `{u['plan_name']}` "
                 f"(proposal {u['proposal_id']}, height {u['plan_height']:,}). Nothing here is live until the publish PR "
                 f"merges at that height.\n\n")
        if error:
            intro += (f"{READER_FAILED}\nThe release notes were not read ({error.splitlines()[-1][:200]}), so this PR only "
                      f"replaces the release number. Read the gaia release notes and add what changed by hand, or close "
                      f"this PR and the bot will try again on its next run.\n\n")
            title += " (release number only)"
        else:
            intro += ("Written by `scripts/hub/release-reader.py` from the gaia release notes, changelog and code diff. "
                      "Each change is listed beside its source below. Check the table against the diff before approving.\n\n")
        pushed = push_branch(branch, f"Hub: update the upcoming docs for gaia {release}")
        if not pushed:
            log(f"{branch}: the release reader changed nothing")
            return None
        ensure_label(repo)
        run(["gh", "pr", "create", "--base", "main", "--head", branch, "--title", title,
             "--body", (intro + summary)[:60000], "--label", CONFIG["label"]])
        log(f"Opened the content PR for {release}" + (" with the release number only" if error else ""))
        pr = pr_at(branch, pushed)
    pr = ensure_signed(repo, pr, branch)
    heads_up(ctx, pr)
    if READER_FAILED in (pr.get("body") or ""):
        alerts.trigger(key, f"Hub docs for {release}: the release notes were not read, {pr['url']} only replaces the release number",
                       {"pr": pr["url"], "fix": "renew CLAUDE_CODE_OAUTH_TOKEN if the run log shows a login error, then close the PR and delete its branch"})
    else:
        alerts.resolve(key)
    linux = u["binaries"].get("linux/amd64")
    checked, desc = check_pr(repo, pr, (linux, None) if linux else release_binary_url(release), tier="next")
    if checked and approved(pr, owners) and pr["mergeable"] != "CONFLICTING":
        if live:
            run(["gh", "pr", "merge", str(pr["number"]), "--squash", "--delete-branch"])
            log(f"Merged the content PR {pr['url']}")
            return None
        log(f"Dry run: would merge the content PR {pr['url']}")
    else:
        log(f"{pr['url']}: waiting for approval" + ("" if checked else f"; release check: {desc}"))
    return pr["url"]


def reader_token_alert(alerts):
    """The Claude token lasts a year and does not renew itself."""
    issued = CONFIG.get("reader_token_issued")
    if not issued:
        return
    expires = datetime.strptime(issued, "%Y-%m-%d").replace(tzinfo=timezone.utc) + timedelta(days=365)
    days = (expires - NOW).days
    if days <= CONFIG["reader_token_warn_days"]:
        alerts.trigger("hub-docs-reader-token",
                       f"The Hub docs bot's Claude token expires in {max(days, 0)} days ({expires:%Y-%m-%d})",
                       {"fix": "run `claude setup-token`, store it as the CLAUDE_CODE_OAUTH_TOKEN secret, update reader_token_issued in scripts/hub/bot-config.json"})
    else:
        alerts.resolve("hub-docs-reader-token")


def publish_notice(ctx, u):
    repo, owners, live = ctx["repo"], ctx["owners"], ctx["live"]
    branch = f"{CONFIG['branch_prefix']}notice-{u['release']}"
    pr = find_pr(branch)
    if pr and pr["state"] in ("MERGED", "CLOSED"):
        return
    if pr is None:
        start_branch(branch)
        set_notice({"proposal": u["proposal_id"], "release": u["release"], "height": u["plan_height"],
                    "time": u.get("estimated_time")})
        if push_branch(branch, f"Hub: announce the gaia {u['release']} upgrade"):
            ensure_label(repo)
            run(["gh", "pr", "create", "--base", "main", "--head", branch,
                 "--title", f"Hub: announce the gaia {u['release']} upgrade at height {u['plan_height']:,}",
                 "--body", f"Adds the upcoming upgrade notice to the Hub pages for proposal {u['proposal_id']}. "
                           f"Merges itself once a Hub code owner approves. The publish PR removes the notice.",
                 "--label", CONFIG["label"]])
            log(f"Opened the notice PR for {u['release']}")
        return
    key = f"hub-docs-{u['release']}-notice"
    if approved(pr, owners) and pr["mergeable"] != "CONFLICTING":
        ctx["alerts"].resolve(key)
        if live:
            run(["gh", "pr", "merge", str(pr["number"]), "--squash", "--delete-branch"])
            log(f"Merged the notice PR {pr['url']}")
        else:
            log(f"Dry run: would merge the notice PR {pr['url']}")
        return
    eta = parse_time(u["estimated_time"]) if u.get("estimated_time") else None
    hours = (eta - NOW).total_seconds() / 3600 if eta else None
    if hours is not None and hours <= max(CONFIG["alert_hours_before"]):
        ctx["alerts"].trigger(key, f"Hub upgrade notice for {u['release']} is not approved, upgrade in about {hours:.0f} hours",
                              {"pr": pr["url"]})
    log(f"{pr['url']}: the notice PR is waiting for a Hub code owner approval")


def close_notice(ctx):
    """Close a notice PR left open for the release the docs already show."""
    release = ctx["current"]
    pr = find_pr(f"{CONFIG['branch_prefix']}notice-{release}")
    if not pr or pr["state"] != "OPEN":
        return
    ctx["alerts"].resolve(f"hub-docs-{release}-notice")
    if ctx["live"]:
        run(["gh", "pr", "close", str(pr["number"]), "--delete-branch",
             "--comment", f"The docs now show gaia {release}, so this notice is no longer needed."])
        log(f"Closed the notice PR {pr['url']}: the docs already show {release}")
    else:
        log(f"Dry run: would close the notice PR {pr['url']}")


def bot_pr(ctx, branch, title, body, build):
    """Find or open one of the bot's single-PR flows. build() edits the
    working tree on a fresh branch from main and returns the rest of the PR
    description. Returns the open PR, or None when it is merged, closed, or
    there was nothing to change."""
    pr = find_pr(branch)
    if pr and pr["state"] == "CLOSED":
        log(f"{branch}: PR was closed by a person, leaving it alone")
    if pr and pr["state"] in ("MERGED", "CLOSED"):
        return None
    if pr is None:
        start_branch(branch)
        body += build()
        pushed = push_branch(branch, title)
        if not pushed:
            log(f"{branch}: nothing to change")
            return None
        ensure_label(ctx["repo"])
        run(["gh", "pr", "create", "--base", "main", "--head", branch, "--title", title,
             "--body", body[:60000], "--label", CONFIG["label"]])
        log(f"Opened {title}")
        pr = pr_at(branch, pushed)
    return ensure_signed(ctx["repo"], pr, branch)


def merge_when_ready(ctx, pr, tag, what):
    checked, desc = check_pr(ctx["repo"], pr, release_binary_url(tag))
    if checked and approved(pr, ctx["owners"]) and pr["mergeable"] != "CONFLICTING":
        if ctx["live"]:
            run(["gh", "pr", "merge", str(pr["number"]), "--squash", "--delete-branch"])
            log(f"Merged the {what} PR {pr['url']}")
        else:
            log(f"Dry run: would merge the {what} PR {pr['url']}")
        return
    log(f"{pr['url']}: waiting for a Hub code owner approval" + ("" if checked else f"; release check: {desc}"))


def reader_note(summary, error):
    """The PR description part about the release reader, then its summary."""
    if not error:
        return ("Written by `scripts/hub/release-reader.py` from the gaia release notes, changelog, code diff and "
                "source state. Each change is listed beside its source below. Check the table against the diff "
                "before approving.\n\n" + summary)
    return (f"{READER_FAILED}\nThe release notes were not read ({error.splitlines()[-1][:200]}), so this PR only "
            f"replaces the release number. Make the page changes by hand, or close this PR and delete its branch "
            f"and the bot will try again on its next run.\n\n" + summary)


def reader_alert(ctx, release, pr):
    key = f"hub-docs-{release}-reader"
    if READER_FAILED in (pr.get("body") or ""):
        ctx["alerts"].trigger(key, f"Hub docs for {release}: the release notes were not read, {pr['url']} only replaces the release number",
                              {"pr": pr["url"], "fix": "renew CLAUDE_CODE_OAUTH_TOKEN if the run log shows a login error, then close the PR and delete its branch"})
    else:
        ctx["alerts"].resolve(key)


def publish_release(ctx, state):
    """A release with no proposal: a patch of the docs version, or a release
    mainnet already runs after a halt."""
    current, alerts = ctx["current"], ctx["alerts"]
    picked = pick_release(state, current, latest_gaia_release())
    if not picked or picked[1] != "chain":
        alerts.resolve("hub-docs-chain-ahead")
    if not picked:
        return
    tag, why = picked
    if not public_release(tag):
        log(f"Mainnet runs {tag}, which has no public gaia release yet; the docs stay on {current}")
        return
    source = has_source(tag)
    if source is None:
        log(f"Could not tell whether the gaia {tag} tag holds source; trying again next run")
        return
    minor = version_tuple(tag)[:2] != version_tuple(current)[:2]
    label = ("" if source else "binary-only ") + tag
    log(f"{'Mainnet runs' if why == 'chain' else 'Patch release'} {label}, docs show {current}, no live proposal names it")
    branch = f"{CONFIG['branch_prefix']}release-{tag}"
    tiers = ("next",) if minor else ("latest", "next")
    if ctx["plan"]:
        log(f"PLAN: release PR {branch}: release reader {current} -> {tag} on "
            + ("hub/next, then freeze" if minor else "hub/latest and hub/next")
            + ("" if source else ", recorded as binary-only"))
        return
    pr = find_pr(branch)
    if pr and pr["state"] == "MERGED":
        verify_live(ctx, tag, pr)
        return

    def build():
        u = {"release": tag, "proposal": None, "running_on_chain": why == "chain",
             "chain_height": state.get("height"), "block_time": state.get("block_time")}
        placeholder = not source or has_source(current) is False
        summary, error = read_release(current, u, kind="release", tiers=tiers,
                                      base_tag=last_source_release(tag) if placeholder else None)
        if minor:
            freeze(current, tag)
        else:
            set_display_version(tag)
        set_binary_only(None if source else tag)
        return reader_note(summary, error)

    if why == "chain":
        body = (f"Mainnet runs gaia `{tag}` (two endpoints agree) and no live upgrade proposal names it, so the "
                f"docs, which show `{current}`, are behind. ")
    else:
        body = (f"`{tag}` is a patch release of `{current}`, which operators install by swapping the binary, with "
                f"no upgrade proposal. ")
    body += ("`hub/next/` is brought to the release and then frozen: `hub/next/` becomes `hub/latest/`, and "
             f"`hub/latest/` is archived as `hub/{current}/`.\n\n" if minor else
             "`hub/latest/` and `hub/next/` are edited in place. It is a patch, so nothing is archived.\n\n")
    if not source:
        body += (f"The `{tag}` tag holds no source: it is a binary-only release. The pages say so and keep the "
                 f"Versions table on the last release with published source. `versions.json` records `binaryOnly`, "
                 f"so the bot opens a follow-up PR once the source is published.\n\n")
    body += f"Merges itself once a Hub code owner approves and the `{STATUS_CONTEXT}` status passes.\n\n"
    title = f"Hub: move the docs to gaia {tag}" + ("" if source else " (binary-only release)")
    pr = bot_pr(ctx, branch, title, body, build)
    if pr is None:
        return
    reader_alert(ctx, tag, pr)
    heads_up(ctx, pr)
    opened = parse_time(pr["createdAt"]) if pr.get("createdAt") else NOW
    if why == "chain" and NOW - opened > timedelta(hours=CONFIG["release_alert_hours"]):
        alerts.trigger("hub-docs-chain-ahead",
                       f"Mainnet runs gaia {tag} but the Hub docs still show {current}: {pr['url']} needs a Hub code owner",
                       {"pr": pr["url"]})
    merge_when_ready(ctx, pr, tag, "release")


def publish_disclosure(ctx):
    """The docs describe a binary-only release whose tag now holds the source."""
    current = ctx["current"]
    if docs_binary_only() != current:
        return
    source = has_source(current)
    if not source:
        log(f"The docs show binary-only {current}; " + ("its source is not published yet" if source is False else "GitHub did not answer"))
        return
    branch = f"{CONFIG['branch_prefix']}disclosure-{current}"
    log(f"The gaia {current} tag now holds the source; the docs still say it is binary-only")
    if ctx["plan"]:
        log(f"PLAN: disclosure PR {branch}: release reader on hub/latest and hub/next, clear binaryOnly")
        return

    def build():
        u = {"release": current, "proposal": None, "source_published_after_release": True}
        summary, error = read_release(current, u, kind="disclosure", tiers=("latest", "next"),
                                      base_tag=last_source_release(current))
        set_binary_only(None)
        return reader_note(summary, error)

    body = (f"gaia `{current}` was published as a binary-only release, and the Hub pages say it cannot be built "
            f"from source. Its tag now holds the source. This PR takes the binary-only notes out of `hub/latest/` "
            f"and `hub/next/`, restores the source build and the exact dependency versions from the tag's `go.mod`, "
            f"and clears `binaryOnly` in `versions.json`. A published gaia security advisory is at most linked from "
            f"the Upgrade history row. The pages never describe the vulnerability.\n\n"
            f"Merges itself once a Hub code owner approves and the `{STATUS_CONTEXT}` status passes.\n\n")
    pr = bot_pr(ctx, branch, f"Hub: gaia {current} source is published", body, build)
    if pr is None:
        return
    reader_alert(ctx, current, pr)
    heads_up(ctx, pr)
    merge_when_ready(ctx, pr, current, "disclosure")


def latest_gaia_release():
    return gh_json(["release", "view", "-R", GAIA, "--json", "tagName,isPrerelease,publishedAt"])


def close_orphans(ctx, state):
    """Close the bot's PRs for a release no live proposal names any more."""
    prs = gh_json(["pr", "list", "--state", "open", "--label", CONFIG["label"], "--json", "number,url,headRefName"])
    for pr in orphaned(prs, state, ctx["current"]):
        release = re.sub(r"^(content|notice)-", "", pr["headRefName"][len(CONFIG["branch_prefix"]):])
        for suffix in ("not-ready", "not-published", "reader", "notice"):
            ctx["alerts"].resolve(f"hub-docs-{release}-{suffix}")
        note = (f"No live upgrade proposal names this release any more (it was rejected, removed, or replaced by "
                f"another plan), so this PR will not publish. If the release reaches mainnet another way, the bot "
                f"opens a new PR for it, and if a new proposal names it again, the bot opens new upgrade PRs.")
        if ctx["live"]:
            ensure_label(ctx["repo"], CONFIG["superseded_label"], "Closed by the Hub docs bot; reopened if the release becomes live", "cfd3d7")
            run(["gh", "pr", "edit", str(pr["number"]), "--add-label", CONFIG["superseded_label"]])
            run(["gh", "pr", "close", str(pr["number"]), "--delete-branch", "--comment", note])
            log(f"Closed {pr['url']}: no live proposal names its release")
        else:
            log(f"Dry run: would close {pr['url']}: no live proposal names its release")


def verify_live(ctx, release, pr):
    key = f"hub-docs-{release}-live"
    try:
        req = urllib.request.Request(CONFIG["live_url"], headers={"User-Agent": "cosmos-docs-hub-upgrade-check"})
        html = urllib.request.urlopen(req, timeout=30).read().decode(errors="replace")
    except Exception as exc:
        html = ""
        log(f"Live check could not load {CONFIG['live_url']}: {exc}")
    if release in html:
        ctx["alerts"].resolve(key)
        return
    merged = parse_time(pr["mergedAt"])
    if NOW - merged > timedelta(minutes=CONFIG["publish_grace_minutes"]):
        ctx["alerts"].trigger(key, f"Hub docs for {release} merged at {merged:%H:%M} UTC but {CONFIG['live_url']} does not show {release}",
                              {"pr": pr["url"]})
    else:
        log(f"Waiting for the site to show {release} (merged {merged:%H:%M} UTC)")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--plan", action="store_true", help="print what would happen and change nothing")
    ap.add_argument("--network", default=CONFIG["network"], choices=["mainnet", "testnet"])
    args = ap.parse_args()

    live = CONFIG["mode"] == "live" and not args.plan
    alerts = Alerts(live)
    state = load_detector().detect(args.network, json.loads((HERE / "endpoints.json").read_text()))
    height = f"{state['height']:,}" if state.get("height") else "unknown"
    log(f"{state['chain_id']} at height {height}: {state['fresh_endpoints']} current endpoints, agreed={state['agreed']}, mode={'plan' if args.plan else CONFIG['mode']}")
    if not state["agreed"]:
        bad = [f"{e['operator']}: {e.get('error', 'disagrees')}" for e in state["endpoints"]]
        alerts.trigger("hub-docs-sources", "Hub docs bot cannot get two independent chain endpoints to agree", {"endpoints": bad})
        log.write_summary()
        return 1
    alerts.resolve("hub-docs-sources")

    ctx = {"repo": None if args.plan else repo_name(), "current": docs_version(), "owners": hub_owners(),
           "alerts": alerts, "live": live, "plan": args.plan}
    log(f"Docs show {ctx['current']}; Hub code owners: {', '.join(sorted(ctx['owners']))}")
    if not version_tuple(ctx["current"]):
        alerts.trigger("hub-docs-version", f"Hub docs version in versions.json is {ctx['current']!r}, not a gaia release, so the bot cannot compare upgrades",
                       {"fix": "set products.hub.latestDisplayVersion to the gaia release hub/latest documents, for example with the versioning freeze"})
        log.write_summary()
        return 0 if args.plan else 1
    alerts.resolve("hub-docs-version")
    reader_token_alert(alerts)
    if not args.plan:
        close_notice(ctx)
        close_orphans(ctx, state)
    upgrade = pick_upgrade(state, ctx["current"])
    if upgrade:
        publish_upgrade(ctx, upgrade)
    else:
        log("No upgrade proposal newer than the docs")
    publish_release(ctx, state)
    publish_disclosure(ctx)
    log.write_summary()
    return 0


if __name__ == "__main__":
    sys.exit(main())
