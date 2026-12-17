#!/usr/bin/env python3
"""
upgrade.py - Refresh the Dockerfile date stamp, npm dependency versions and
GitHub workflow action/Node versions.

Targets:
  - Dockerfile   -> `LABEL version` and `ENV MUNDANA_UPGRADE` set to today
                    (YYMMDD), which busts the Docker layer cache so the next
                    `make docker` runs a fresh `apt-get dist-upgrade`. The
                    base image (jrmsdev/claude-devel) is maintained elsewhere.
  - package.json -> each dependency/devDependency range is bumped to the
                    newest stable, non-deprecated release, then `npm install`
                    syncs package-lock.json and node_modules. @types/node
                    stays on the local Node major (the one CI uses too).
  - .github/workflows/*.yml
                 -> `uses: owner/repo@vN` action refs move to the newest
                    release's major (keeping the pin precision: v4 -> v5,
                    v4.1.2 -> v5.0.1), and `node-version:` follows the
                    local `node --version` (the Node the dev container
                    ships), so CI builds and tests on the same Node major
                    used for development and by the package solver's
                    engines check. A newer Node.js LTS major is only
                    reported. Major changes (up or down) are only applied
                    with --major (minor mode reports them).
                    Branch/SHA refs, local/docker actions and node aliases
                    (lts/*) are left alone. Only the latest release is
                    looked up, so a fully pinned ref is not moved within its
                    old major. Set GITHUB_TOKEN (or GH_TOKEN) to avoid the
                    unauthenticated GitHub API rate limit (60 requests/hour).

How package.json versions are chosen:

  Default (minor mode): each package stays within its current major (within
  its current minor for 0.x, matching caret semantics). Newer majors are
  reported but not applied.

  --major: each package may move to any newer major. Bumping every package to
  its latest version on its own would break peer dependencies (e.g. the latest
  @sveltejs/vite-plugin-svelte requires a newer vite *and* svelte), so the
  script searches for a *consistent set* of versions instead:

    * candidates per package: the newest release of every compatibility line
      (major, or minor for 0.x) from the current line upward, plus the
      current version itself as a last resort;
    * a set is consistent when every package's peerDependencies on other
      packages in package.json are satisfied by the versions chosen for them;
    * candidates whose engines.node does not accept the local `node --version`
      are dropped (the current version is always kept);
    * the search is a backtracking one that prefers newer versions, deciding
      the most depended-upon packages (svelte, vite, typescript, ...) first,
      so the core of the stack gets the newest versions its plugins support.

  Minor mode uses the same peer/engine check, with only the newest in-line
  version and the current version as candidates.

  A package that is held back below its newest major is reported with the
  constraint that blocked it.

After a package.json update `npm install` refreshes package-lock.json (not in
--dry-run); then run `make test`. Major bumps can need code migrations that no peer check
can catch (e.g. Svelte 4 -> 5): review the changelogs.

Usage:
  python3 upgrade.py [--major] [--dry-run]
"""

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

WORKSPACE    = Path(__file__).parent
DOCKERFILE   = WORKSPACE / "Dockerfile"
PACKAGE_JSON = WORKSPACE / "package.json"
WORKFLOWS_DIR = WORKSPACE / ".github" / "workflows"

DEP_SECTIONS = ("dependencies", "devDependencies")

NPM_REGISTRY = "https://registry.npmjs.org/"
# Abbreviated metadata: much smaller than the full packument, and still
# carries peerDependencies, engines and deprecated.
NPM_ACCEPT   = "application/vnd.npm.install-v1+json"

SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
SPEC_RE   = re.compile(r"^([\^~]?)(\d+\.\d+\.\d+)$")


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

def fetch_json(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code} fetching {url}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Network error fetching {url}: {e.reason}") from e


# ---------------------------------------------------------------------------
# Dockerfile date stamp
# ---------------------------------------------------------------------------

DOCKER_TARGETS = [
    ("LABEL version", r'LABEL version="(\S+)"', 'LABEL version="{}"'),
    ("MUNDANA_UPGRADE", r"ENV MUNDANA_UPGRADE=(\S+)", "ENV MUNDANA_UPGRADE={}"),
]


def run_dockerfile(args):
    print("[Dockerfile]")
    today   = datetime.date.today().strftime("%y%m%d")
    content = DOCKERFILE.read_text()
    changed = False

    for name, pattern, template in DOCKER_TARGETS:
        m = re.search(pattern, content)
        if not m:
            raise RuntimeError(f"{name}: pattern {pattern!r} not found in {DOCKERFILE.name}")
        current = m.group(1)
        if current == today:
            print(f"  ok        {name} {current}")
            continue
        content = content[:m.start()] + template.format(today) + content[m.end():]
        print(f"  updated   {name} {current} -> {today}")
        changed = True

    if changed and not args.dry_run:
        DOCKERFILE.write_text(content)
    return changed


# ---------------------------------------------------------------------------
# Semver ranges (the subset npm packages use in peerDependencies / engines)
# ---------------------------------------------------------------------------

def parse_semver(v):
    """Return (major, minor, patch) for a stable X.Y.Z version, else None."""
    m = SEMVER_RE.match(v)
    return tuple(int(x) for x in m.groups()) if m else None


def fmt(v):
    return ".".join(str(x) for x in v)


_PARTIAL_RE = re.compile(
    r"^v?(\d+|[xX*])(?:\.(\d+|[xX*]))?(?:\.(\d+|[xX*]))?"
    r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
)
_COMP_RE = re.compile(r"^(>=|<=|>|<|=|\^|~>?|)(.*)$")


def _partial(s):
    """'1.2' -> [1, 2]; '1.x' -> [1]; '*' / '' -> []. Prerelease tags are
    dropped: only stable versions are ever tested against a range."""
    if s in ("", "*", "x", "X"):
        return []
    m = _PARTIAL_RE.match(s)
    if not m:
        raise ValueError(f"unsupported version {s!r}")
    out = []
    for part in m.groups():
        if part is None or part in ("x", "X", "*"):
            break
        out.append(int(part))
    return out


def _bump(p):
    """Exclusive upper bound for a partial version: [1] -> 2.0.0, [1,2] -> 1.3.0."""
    p = list(p)
    p[-1] += 1
    return tuple(p + [0] * (3 - len(p)))


def _fill(p):
    return tuple(list(p) + [0] * (3 - len(p)))


def _comparator(token):
    """One range token -> list of (op, version) primitives, op in >= > < <= =."""
    op, rest = _COMP_RE.match(token).groups()
    p = _partial(rest)
    if not p:
        return [] if op in ("", "=", ">=", "<=", "^", "~", "~>") else [("<", (0, 0, 0))]
    if op in ("", "="):
        return [("=", tuple(p))] if len(p) == 3 else [(">=", _fill(p)), ("<", _bump(p))]
    if op == "^":
        lo = _fill(p)
        nz = next((i for i, x in enumerate(p) if x != 0), None)
        if nz is None:  # ^0, ^0.0, ^0.0.0
            return [(">=", lo), ("<", _bump(p))]
        return [(">=", lo), ("<", _bump(p[:nz + 1]))]
    if op in ("~", "~>"):
        return [(">=", _fill(p)), ("<", _bump(p[:2] if len(p) >= 2 else p))]
    if op == ">":
        return [(">", tuple(p))] if len(p) == 3 else [(">=", _bump(p))]
    if op == ">=":
        return [(">=", _fill(p))]
    if op == "<":
        return [("<", _fill(p))]
    if op == "<=":
        return [("<=", tuple(p))] if len(p) == 3 else [("<", _bump(p))]
    raise ValueError(f"unsupported operator {op!r}")


def parse_range(rng):
    """npm range string -> list of alternatives, each a list of primitives."""
    alternatives = []
    for alt in rng.split("||"):
        alt = re.sub(r"(>=|<=|>|<|=|\^|~>?)\s+", r"\1", alt.strip())
        hyphen = re.match(r"^(\S+)\s+-\s+(\S+)$", alt)
        if hyphen:
            lo, hi = _partial(hyphen.group(1)), _partial(hyphen.group(2))
            prims = [(">=", _fill(lo))] if lo else []
            if hi:
                prims.append(("<=", tuple(hi)) if len(hi) == 3 else ("<", _bump(hi)))
            alternatives.append(prims)
            continue
        prims = []
        for token in alt.split():
            prims.extend(_comparator(token))
        alternatives.append(prims)
    return alternatives


_OPS = {
    "=":  lambda a, b: a == b,
    ">":  lambda a, b: a > b,
    ">=": lambda a, b: a >= b,
    "<":  lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
}


def satisfies(version, rng):
    """True if the stable version tuple satisfies the npm range string.
    An unparseable range is treated as not satisfied."""
    try:
        alternatives = parse_range(rng)
    except ValueError:
        return False
    return any(all(_OPS[op](version, v) for op, v in prims) for prims in alternatives)


# ---------------------------------------------------------------------------
# npm metadata
# ---------------------------------------------------------------------------

class Candidate:
    def __init__(self, version, meta):
        self.version = version
        self.peers   = meta.get("peerDependencies") or {}
        engines      = meta.get("engines")
        self.engine  = engines.get("node") if isinstance(engines, dict) else None

    def __repr__(self):
        return fmt(self.version)


def fetch_versions(name):
    """{version tuple: Candidate} for every stable version, and the set of
    deprecated versions."""
    url  = NPM_REGISTRY + urllib.parse.quote(name, safe="@")
    data = fetch_json(url, headers={"Accept": NPM_ACCEPT})
    out, deprecated = {}, set()
    for v, meta in data.get("versions", {}).items():
        parsed = parse_semver(v)
        if not parsed:
            continue
        out[parsed] = Candidate(parsed, meta)
        if meta.get("deprecated"):
            deprecated.add(parsed)
    if not out:
        raise RuntimeError(f"{name}: no stable versions found on npm")
    return out, deprecated


def line_of(v):
    """Compatibility line: major, or (0, minor) for 0.x."""
    return (0, v[1]) if v[0] == 0 else (v[0],)


def node_version():
    try:
        out = subprocess.run(["node", "--version"], capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    return parse_semver(out.strip().lstrip("v"))


# ---------------------------------------------------------------------------
# Version set solver
# ---------------------------------------------------------------------------

def peer_conflicts(name, cand, chosen):
    """Peer-range violations between `name@cand` and the already chosen set,
    in both directions, as human-readable strings."""
    out = []
    for peer, rng in cand.peers.items():
        if peer in chosen and not satisfies(chosen[peer].version, rng):
            out.append(f"{name}@{cand} needs {peer} {rng}, have {chosen[peer]}")
    for other, oc in chosen.items():
        rng = oc.peers.get(name)
        if rng is not None and not satisfies(cand.version, rng):
            out.append(f"{other}@{oc} needs {name} {rng}")
    return out


def solve(order, candidates):
    """Backtracking search, newest candidates first, in `order`. Returns
    {name: Candidate} or None."""
    chosen = {}

    def step(i):
        if i == len(order):
            return True
        name = order[i]
        for cand in candidates[name]:
            if peer_conflicts(name, cand, chosen):
                continue
            chosen[name] = cand
            if step(i + 1):
                return True
            del chosen[name]
        return False

    return dict(chosen) if step(0) else None


# Packages whose major must match the local Node major (`node --version`),
# which the workflows' node-version follows too.
NODE_MAJOR_PACKAGES = {"@types/node"}


def build_candidates(name, current, versions, deprecated, node, major):
    """Candidate list for one package, newest first. The current version is
    always the last resort, whatever its engine or deprecation status."""
    cur_line = line_of(current)
    best_per_line = {}
    for v, cand in versions.items():
        if v <= current or v in deprecated:
            continue
        if name in NODE_MAJOR_PACKAGES and node and v[0] != node[0]:
            continue
        if not major and line_of(v) != cur_line:
            continue
        if node and cand.engine and not satisfies(node, cand.engine):
            continue
        ln = line_of(v)
        if ln not in best_per_line or v > best_per_line[ln].version:
            best_per_line[ln] = cand
    out = sorted(best_per_line.values(), key=lambda c: c.version, reverse=True)
    cur = versions.get(current) or Candidate(current, {})
    return out + [cur]


def solve_order(names, candidates):
    """Most depended-upon packages first (they anchor the stack), then
    package.json order."""
    weight = {n: 0 for n in names}
    for n in names:
        peers = set()
        for c in candidates[n]:
            peers.update(p for p in c.peers if p in weight and p != n)
        for p in peers:
            weight[p] += 1
    return sorted(names, key=lambda n: -weight[n])


def hold_reason(name, newest, chosen, node):
    """Why `name` did not get `newest`, given the final solution."""
    if name in NODE_MAJOR_PACKAGES and node and newest.version[0] != node[0]:
        return f"kept on the local node major {node[0]}"
    if node and newest.engine and not satisfies(node, newest.engine):
        return f"needs node {newest.engine}, have {fmt(node)}"
    others = {n: c for n, c in chosen.items() if n != name}
    conflicts = peer_conflicts(name, newest, others)
    return "; ".join(conflicts) if conflicts else "no consistent set with it"


def run_package_json(args):
    print(f"[package.json] ({'major' if args.major else 'minor'} mode)")
    pkg  = json.loads(PACKAGE_JSON.read_text())
    node = node_version()
    if node is None:
        print("  warning   node not found: engines.node is not checked")

    deps, errors = {}, []  # name -> (section, prefix, current, versions, deprecated)
    for section in DEP_SECTIONS:
        for name, spec in pkg.get(section, {}).items():
            m = SPEC_RE.match(spec)
            if not m:
                print(f"  skip      {name} {spec} (unsupported range)")
                continue
            try:
                versions, deprecated = fetch_versions(name)
            except Exception as e:
                print(f"  ERROR     {name}: {e}")
                errors.append(name)
                continue
            deps[name] = (section, m.group(1), parse_semver(m.group(2)), versions, deprecated)
    if errors:
        raise RuntimeError(f"failed to fetch: {', '.join(errors)}")

    candidates = {
        name: build_candidates(name, cur, versions, dep, node, args.major)
        for name, (_s, _p, cur, versions, dep) in deps.items()
    }
    chosen = solve(solve_order(list(deps), candidates), candidates)
    if chosen is None:
        raise RuntimeError(
            "no consistent version set found: the current package.json "
            "already violates a peer dependency (check `npm ls`)")

    changed = False
    for name, (section, prefix, current, versions, deprecated) in deps.items():
        target = chosen[name].version
        spec   = pkg[section][name]

        # Newest version that we would want, for the "held back" note.
        usable = [v for v in versions if v not in deprecated and v > target]
        if not args.major:
            usable = [v for v in usable if line_of(v) == line_of(current)]
        newest = max(usable, default=None)
        note = ""
        if newest is not None:
            note = f"  (held below {fmt(newest)}: {hold_reason(name, versions[newest], chosen, node)})"
        elif not args.major and name not in NODE_MAJOR_PACKAGES:
            top = max((v for v in versions if v not in deprecated), default=target)
            if line_of(top) != line_of(target) and top > target:
                note = f"  (new major available: {fmt(top)}, use --major)"

        if target == current:
            print(f"  ok        {name} {spec}{note}")
            continue
        new_spec = f"{prefix}{fmt(target)}"
        label = "MAJOR   " if line_of(target) != line_of(current) else "outdated"
        print(f"  {label}  {name} {spec} -> {new_spec}{note}")
        pkg[section][name] = new_spec
        changed = True

    if changed and not args.dry_run:
        PACKAGE_JSON.write_text(json.dumps(pkg, indent=2, ensure_ascii=False) + "\n")
        print(f"  updated   {PACKAGE_JSON.name}")
        print("  running   npm install")
        subprocess.run(["npm", "install"], cwd=WORKSPACE, check=True)
        print("  updated   package-lock.json (run `make test`)")
    return changed


# ---------------------------------------------------------------------------
# GitHub workflows
# ---------------------------------------------------------------------------

GITHUB_API = "https://api.github.com/"
NODE_DIST  = "https://nodejs.org/dist/index.json"

# `- uses: owner/repo[/path]@ref` (optionally quoted, optionally with a
# trailing comment). Local (./) and docker:// actions do not match.
USES_RE = re.compile(
    r"""(?P<pre>^\s*(?:-\s+)?uses:\s*['"]?)"""
    r"(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(?P<path>/[^@\s'\"]*)?"
    r"@(?P<ref>[^\s'\"#]+)",
    re.MULTILINE,
)
# `node-version: '20'` / `20.x` / `20.11.1`. Aliases (lts/*, node) and
# node-version-file do not match.
NODE_RE = re.compile(
    r"""(?P<pre>^\s*node-version:\s*['"]?)(?P<ver>\d+(?:\.(?:\d+|x))*)(?=['"]?\s*(?:#|$))""",
    re.MULTILINE,
)
ACTION_REF_RE = re.compile(r"^v(\d+)(?:\.(\d+))?(?:\.(\d+))?$")


def github_headers():
    headers = {"Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def latest_action_release(repo, cache):
    """Newest stable vX.Y.Z release tag of an action repo, as a tuple."""
    if repo not in cache:
        data = fetch_json(f"{GITHUB_API}repos/{repo}/releases/latest", github_headers())
        tag  = data.get("tag_name", "")
        m    = ACTION_REF_RE.match(tag)
        if not m:
            raise RuntimeError(f"{repo}: latest release tag {tag!r} is not vX.Y.Z")
        cache[repo] = _fill([int(x) for x in m.groups() if x is not None])
    return cache[repo]


def tag_exists(repo, tag):
    try:
        fetch_json(f"{GITHUB_API}repos/{repo}/git/ref/tags/{tag}", github_headers())
        return True
    except RuntimeError as e:
        if "HTTP 404" in str(e):
            return False
        raise


def latest_node_lts():
    """Newest Node.js LTS release, as a tuple."""
    data = fetch_json(NODE_DIST)
    lts  = [parse_semver(r["version"].lstrip("v")) for r in data if r.get("lts")]
    lts  = [v for v in lts if v]
    if not lts:
        raise RuntimeError("no Node.js LTS release found")
    return max(lts)


def report_newer_lts(local):
    """Informational only: say when Node.js has an LTS major newer than the
    local one. Workflows follow the local Node, so moving to it means
    updating the dev container first. A failed lookup is only a warning."""
    try:
        lts = latest_node_lts()
    except Exception as e:
        print(f"  warning   could not check the latest Node.js LTS: {e}")
        return
    if lts[0] > local[0]:
        print(f"  note      newer Node.js LTS available: {lts[0]} "
              f"(local node is {fmt(local)}; workflows follow the local node)")


def action_target(repo, ref, args, cache):
    """(new_ref or None, note) for one `uses:` ref. Keeps the pinning style:
    a major-only ref (v4) moves to the newest major's floating tag, a full
    ref (v4.1.2) to the newest full release tag."""
    m = ACTION_REF_RE.match(ref)
    if not m:
        return None, "skip (not a vN[.N[.N]] tag)"
    parts   = [int(x) for x in m.groups() if x is not None]
    latest  = latest_action_release(repo, cache)
    if len(parts) == 1:
        current, target = parts[0], latest[0]
        if target <= current:
            return None, ""
        if not args.major:
            return None, f"(new major available: v{target}, use --major)"
        if not tag_exists(repo, f"v{target}"):
            return None, f"(v{fmt(latest)} released, but no floating v{target} tag yet)"
        return f"v{target}", ""
    current = _fill(parts)
    if latest <= current:
        return None, ""
    if latest[0] != current[0] and not args.major:
        return None, f"(new major available: v{fmt(latest)}, use --major)"
    return "v" + ".".join(str(x) for x in latest[:len(parts)]), ""


def node_target(ver, local, args):
    """(new_ver or None, note) for one node-version value. Moves to the
    local Node version (`node --version`), keeping the spec's precision
    (20 / 20.x / 20.11.1). A major change, in either direction, needs
    --major."""
    parts = ver.split(".")
    major = int(parts[0])
    if local[0] == major:
        if len(parts) == 3 and "x" not in parts \
                and tuple(int(x) for x in parts) != local:
            return fmt(local), ""
        return None, ""
    if not args.major:
        return None, f"(local node is {fmt(local)}, use --major)"
    if len(parts) == 1:
        return str(local[0]), ""
    if "x" in parts:
        return ".".join([str(local[0])] + parts[1:]), ""
    return fmt(local), ""


def run_workflows(args):
    print(f"[workflows] ({'major' if args.major else 'minor'} mode)")
    files = sorted(WORKFLOWS_DIR.glob("*.y*ml")) if WORKFLOWS_DIR.is_dir() else []
    if not files:
        print("  ok        no workflow files")
        return False

    cache, errors, changed = {}, [], False
    local = node_version()
    if local is None:
        print("  warning   node not found: node-version is not checked")
    for path in files:
        content = path.read_text()
        edits   = []  # (start, end, replacement)

        for m in USES_RE.finditer(content):
            repo, ref = m.group("repo"), m.group("ref")
            label = f"{path.name}: {repo}{m.group('path') or ''}@{ref}"
            try:
                new_ref, note = action_target(repo, ref, args, cache)
            except Exception as e:
                print(f"  ERROR     {label}: {e}")
                errors.append(repo)
                continue
            if new_ref is None:
                if note.startswith("skip"):
                    print(f"  skip      {label} {note[len('skip '):]}")
                else:
                    print(f"  ok        {label}" + (f"  {note}" if note else ""))
                continue
            kind = "MAJOR   " if ACTION_REF_RE.match(new_ref).group(1) != ACTION_REF_RE.match(ref).group(1) else "outdated"
            print(f"  {kind}  {label} -> {new_ref}")
            edits.append((m.start("ref"), m.end("ref"), new_ref))

        for m in NODE_RE.finditer(content) if local else ():
            ver   = m.group("ver")
            label = f"{path.name}: node-version {ver}"
            new_ver, note = node_target(ver, local, args)
            if new_ver is None:
                print(f"  ok        {label}" + (f"  {note}" if note else ""))
                continue
            kind = "MAJOR   " if new_ver.split(".")[0] != ver.split(".")[0] else "outdated"
            print(f"  {kind}  {label} -> {new_ver}")
            edits.append((m.start("ver"), m.end("ver"), new_ver))

        if edits:
            changed = True
            for start, end, new in sorted(edits, reverse=True):
                content = content[:start] + new + content[end:]
            if not args.dry_run:
                path.write_text(content)
                print(f"  updated   {path.relative_to(WORKSPACE)}")

    if local:
        report_newer_lts(local)

    if errors:
        raise RuntimeError(f"failed to check: {', '.join(sorted(set(errors)))}")
    return changed


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

CHECKS = [
    run_dockerfile,
    run_package_json,
    run_workflows,
]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--major", action="store_true",
                    help="allow major upgrades (peer- and engine-consistent)")
    ap.add_argument("--dry-run", action="store_true",
                    help="report what would change, write nothing")
    args = ap.parse_args()

    any_updated = False
    any_error   = False

    for fn in CHECKS:
        try:
            updated = fn(args)
            any_updated = any_updated or updated
        except Exception as e:
            print(f"  ERROR: {e}")
            any_error = True
        print()

    if any_error:
        print("Finished with errors.")
        sys.exit(1)
    elif any_updated:
        print("Dry run: nothing written." if args.dry_run else "All updates applied.")
    else:
        print("Everything is up to date.")


if __name__ == "__main__":
    main()
