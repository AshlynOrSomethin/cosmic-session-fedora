#!/usr/bin/env python3
"""Finish an in-progress merge of Fedora dist-git into this fork.

Run after `git merge --no-commit --no-ff fedora/f45`. Several files change on
every upstream bump and always conflict with this fork's edits, so instead of
resolving hunks we take upstream's copy and re-apply the fork's changes:

  cosmic-session.spec  upstream's spec, plus: Release "<n>.1%{?dist}" (final
                       value is recomputed from Koji by update-release.py),
                       cosmic-term Requires -> Suggests, cosmic-player
                       Suggests, and an explicit %changelog.
  .gitignore           upstream's, unchanged. The fork's tarballs are tracked,
                       so they stay tracked despite matching ignore rules.
  sources              deleted; tarballs are committed instead of using
                       Fedora's lookaside cache.
  *.tar.gz             the files listed in upstream's `sources` are downloaded
                       from the lookaside cache, verified against their
                       SHA512, and committed; older tarballs are removed.

Exits non-zero if anything is still unmerged afterwards, so the workflow can
abort and open an issue instead of committing a broken tree.
"""
import hashlib
import os
import re
import subprocess
import sys
import urllib.request
from datetime import date

UPSTREAM = os.environ.get("UPSTREAM_REF", "fedora/f45")
SPEC = "cosmic-session.spec"
LOOKASIDE = (
    "https://src.fedoraproject.org/repo/pkgs/rpms/cosmic-session/"
    "{name}/sha512/{digest}/{name}"
)
# Tarballs this fork commits; anything matching that isn't in the current
# `sources` list is stale and gets removed.
TARBALL_RE = re.compile(r"^(cosmic-session|vendor)-.+\.tar\.gz$")
AUTHOR = "AshlynOrSomethin <31773733+AshlynOrSomethin@users.noreply.github.com>"


def git(*args, check=True):
    return subprocess.run(
        ["git", *args], check=check, text=True, capture_output=True
    ).stdout


def patch_spec(upstream_spec, old_spec):
    spec = upstream_spec

    version = re.search(r"^Version:\s*(\S+)", spec, re.M).group(1)

    # Release: fallback only; update-release.py replaces it with Fedora's
    # release + ".1" once Koji has a build for this version.
    spec, n = re.subn(
        r"^Release:.*$",
        "# Fedora's release for this version, plus our own \".1\" suffix so this\n"
        "# package always wins over Fedora's official build of the same version.\n"
        "Release:        1.1%{?dist}",
        spec,
        count=1,
        flags=re.M,
    )
    if n != 1:
        raise SystemExit("could not find Release: line in upstream spec")

    # cosmic-term: hard Requires -> Suggests.
    spec, n = re.subn(
        r"^Requires:(\s+)cosmic-term\b(.*)$",
        r"#Requires:\1cosmic-term\2",
        spec,
        count=1,
        flags=re.M,
    )
    if n != 1:
        print("note: upstream spec no longer has 'Requires: cosmic-term'")

    suggests = (
        "Suggests:       cosmic-term >= %{cosmic_minver}\n"
        "Suggests:       cosmic-player >= %{cosmic_minver}\n"
    )
    m = re.search(r"^Recommends:\s+cosmic-wallpapers.*\n", spec, re.M)
    if m is None:
        # Fall back to right after the last top-level Requires line.
        m = list(re.finditer(r"^Requires:.*\n", spec, re.M))[-1]
    spec = spec[: m.end()] + suggests + spec[m.end():]

    # Explicit changelog (upstream uses %autochangelog, which needs the Fedora
    # dist-git history and the explicit Release above).
    old_entries = ""
    if "%changelog\n" in old_spec:
        old_entries = old_spec.split("%changelog\n", 1)[1].lstrip("\n")
    entry = (
        f"* {date.today().strftime('%a %b %d %Y')} {AUTHOR} - {version}-1.1\n"
        f"- Update to {version}, re-apply fork changes onto Fedora's spec\n"
        "- cosmic-term and cosmic-player are Suggests instead of Requires\n\n"
    )
    if "%autochangelog" in spec:
        spec = spec.replace("%autochangelog", (entry + old_entries).rstrip("\n"))
    else:
        print("note: upstream spec has no %autochangelog, leaving %changelog alone")
    if not spec.endswith("\n"):
        spec += "\n"
    return spec, version


def parse_sources(text):
    return re.findall(r"^SHA512 \((.+?)\) = ([0-9a-f]{128})$", text, re.M)


def sha512(path):
    h = hashlib.sha512()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch_sources(sources):
    for name, digest in sources:
        if os.path.exists(name) and sha512(name) == digest:
            print(f"{name}: already present")
        else:
            print(f"{name}: downloading")
            url = LOOKASIDE.format(name=name, digest=digest)
            tmp = name + ".part"
            urllib.request.urlretrieve(url, tmp)
            if sha512(tmp) != digest:
                os.remove(tmp)
                raise SystemExit(f"{name}: SHA512 mismatch after download")
            os.replace(tmp, name)
        # -f: upstream's .gitignore lists these names.
        git("add", "-f", name)

    wanted = {name for name, _ in sources}
    for name in git("ls-files").splitlines():
        if TARBALL_RE.match(name) and name not in wanted:
            print(f"{name}: removing stale tarball")
            git("rm", "-q", "-f", name)


def main():
    upstream_spec = git("show", f"{UPSTREAM}:{SPEC}")
    old_spec = git("show", f"HEAD:{SPEC}")
    sources = parse_sources(git("show", f"{UPSTREAM}:sources"))
    if not sources:
        raise SystemExit("no entries found in upstream's sources file")

    spec, version = patch_spec(upstream_spec, old_spec)
    with open(SPEC, "w") as f:
        f.write(spec)
    git("add", SPEC)

    git("checkout", UPSTREAM, "--", ".gitignore")
    git("rm", "-q", "-f", "--ignore-unmatch", "sources")
    fetch_sources(sources)

    unmerged = git("diff", "--name-only", "--diff-filter=U").split()
    if unmerged:
        print("unresolved conflicts: " + ", ".join(unmerged), file=sys.stderr)
        return 1
    print(f"ready to commit: {version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
