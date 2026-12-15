#!/usr/bin/env bash
# Publish a freshly built codex as a prerelease of this repository, after the
# check that needs no Mac (check-snow-leopard-macho.py). The device checks on
# the real Mac come later (promote-device-checked-releases.sh on the build
# host); only then does the prerelease become a release.
#
#   GH_TOKEN=... GH_REPO=owner/name \
#       publish-prerelease.sh REF BINARY UPSTREAM_COMMIT RECIPE_ID [BUILD_NOTES]
#
# BUILD_NOTES is the build's MANIFEST.txt or log; it says whether the Code
# Mode helper could not be built for this target.
#
# The tag points at a release marker commit of its own, dated by the day
# upstream published the version (release-marker-date.py), so that the
# release list stays in version order. Nothing is published for a version
# that is already released here, or that upstream has not published as a
# final release. DRY_RUN=1 checks and prepares everything and publishes
# nothing. Optional: UPSTREAM_REPO (openai/codex), DEFAULT_BRANCH (master),
# OUT_DIR (where the archive and notes are made; a new temporary directory).
set -euo pipefail
[[ $# -eq 4 || $# -eq 5 ]] || { echo "usage: $0 REF BINARY UPSTREAM_COMMIT RECIPE_ID [BUILD_LOG]" >&2; exit 2; }
ref=$1 binary=$2 commit=$3 recipe=$4 build_log=${5:-}
: "${GH_REPO:?set GH_REPO to owner/name}"
upstream=${UPSTREAM_REPO:-openai/codex}
branch=${DEFAULT_BRANCH:-master}
here=$(cd "$(dirname "$0")" && pwd)
python=${PYTHON:-python3}
[[ "$ref" =~ ^rust-v([0-9]+\.[0-9]+\.[0-9]+)$ ]] || { echo "$ref: not a final release ref" >&2; exit 2; }
version=${BASH_REMATCH[1]}
[[ "$commit" =~ ^[0-9a-f]{40}$ ]] || { echo "invalid upstream commit: $commit" >&2; exit 2; }
[[ -f "$binary" ]] || { echo "no binary at $binary" >&2; exit 2; }

if gh release view "$ref" -R "$GH_REPO" >/dev/null 2>&1; then
    echo "$ref: already released here; nothing to do"
    exit 0
fi
upstream_date=$(gh api "repos/$upstream/releases/tags/$ref" \
    --jq 'select(.draft == false and .prerelease == false) | .published_at' 2>/dev/null || true)
if [[ -z "$upstream_date" ]]; then
    echo "$ref: $upstream has not published it as a final release; not publishing"
    exit 0
fi

out=${OUT_DIR:-$(mktemp -d)}
mkdir -p "$out"
report="$out/static-check.json"
if ! "$python" "$here/check-snow-leopard-macho.py" "$binary" --json "$report"; then
    echo "$ref: the binary failed the 10.6.8 load check; not publishing" >&2
    exit 1
fi
if grep -a -q -E 'OneDrive|C:\\Users|/Users/pangin|/g/Codex' "$binary"; then
    echo "$ref: the binary names a local path; not publishing" >&2
    exit 1
fi
sha=$(sha256sum "$binary" | cut -c1-64)

if grep -a -q -F "api.github.com/repos/$GH_REPO/releases/latest" "$binary"; then
    feed_note="- The update check and the update notices point at this repository's releases instead of \`$upstream\`."
else
    feed_note="- Update notices in this build still come from \`$upstream\`; the Snow Leopard builds are published here."
fi
helper_note=""
if [[ -n "$build_log" && -f "$build_log" ]] && grep -q -E 'code_mode_host_status=unsupported|code-mode-host-status=unsupported|codex-code-mode-host: unsupported' "$build_log"; then
    helper_note="- The Code Mode helper (\`codex-code-mode-host\`) is not included: its V8 sandbox has no 32-bit macOS build. The CLI itself is complete."
fi
static=$("$python" -c '
import json, sys
r = json.load(open(sys.argv[1]))
print("minimum macOS %s, %d system libraries, %d imported symbols"
      % (r["min_os"], len(r["libraries"]), r["imports_checked"]))' "$report")

archive="codex-$version-i386-apple-darwin.tar.gz"
mkdir -p "$out/stage"
cp "$binary" "$out/stage/codex"
tar --owner=0 --group=0 --numeric-owner --mode=755 -czf "$out/$archive" -C "$out/stage" codex
rm -rf "${out:?}/stage"
archive_sha=$(sha256sum "$out/$archive" | cut -c1-64)
printf '%s  %s\n%s  codex\n' "$archive_sha" "$archive" "$sha" > "$out/SHA256SUMS"
cat > "$out/NOTES.md" <<EOF
Codex CLI $version for Mac OS X 10.6 Snow Leopard on 32-bit Intel (i386).

Built from upstream [\`$upstream\` \`$ref\`](https://github.com/$upstream/releases/tag/$ref) (commit \`$commit\`) with this kit's recipe \`$recipe\`, cross-compiled for \`i686-apple-darwin\`, minimum macOS 10.6.

## Files

| File | SHA-256 |
|---|---|
| \`$archive\` | \`$archive_sha\` |
| \`codex\` (inside the archive) | \`$sha\` |

## Install

Snow Leopard's own \`curl\` cannot reach GitHub's TLS, so download the archive on another machine and copy it over. Then, on the Mac:

\`\`\`sh
shasum -a 256 $archive
mkdir -p ~/.local/bin
tar -xzf $archive -C ~/.local/bin
~/.local/bin/codex --version
\`\`\`

<!-- snow-leopard-device-check: pending -->
## Not checked on a real Mac yet

This build was published automatically. It passed the check that needs no Mac: it loads on Mac OS X 10.6.8 ($static, all present in 10.6.8). It has not yet run on the 2006 MacBook Pro this project tests on; it becomes a release once it passes the device checks there.
<!-- /snow-leopard-device-check -->

## Differences from upstream

$feed_note
$helper_note
EOF
sed -i '/^$/N;/^\n$/D' "$out/NOTES.md"

gh api --paginate "repos/$GH_REPO/releases?per_page=100" --jq '.[] | {tag_name, created_at}' |
    "$python" -c 'import json,sys; print(json.dumps([json.loads(l) for l in sys.stdin if l.strip()]))' \
    > "$out/releases.json"
date=$("$python" "$here/release-marker-date.py" "$ref" "$upstream_date" "$out/releases.json")
head=$(gh api "repos/$GH_REPO/git/ref/heads/$branch" --jq .object.sha)
tree=$(gh api "repos/$GH_REPO/git/commits/$head" --jq .tree.sha)
message="Release marker for $ref

Dated by the day upstream published ${version} (${upstream_date%%T*}), so the
release list on GitHub sorts in version order. The tree is the kit at ${head:0:7}."
echo "$ref: codex $sha, marker dated $date on ${head:0:7}"
if [[ -n "${DRY_RUN:-}" ]]; then
    echo "$ref: dry run; prepared in $out"
    exit 0
fi

marker=$("$python" -c '
import json, sys
ref, tree, head, date, message = sys.argv[1:]
who = {"name": "github-actions[bot]",
       "email": "41898282+github-actions[bot]@users.noreply.github.com", "date": date}
print(json.dumps({"message": message, "tree": tree, "parents": [head],
                  "author": who, "committer": who}))' "$ref" "$tree" "$head" "$date" "$message" |
    gh api -X POST "repos/$GH_REPO/git/commits" --input - --jq .sha)
if gh api "repos/$GH_REPO/git/ref/tags/$ref" >/dev/null 2>&1; then
    gh api -X PATCH "repos/$GH_REPO/git/refs/tags/$ref" -f sha="$marker" -F force=true >/dev/null
else
    gh api -X POST "repos/$GH_REPO/git/refs" -f ref="refs/tags/$ref" -f sha="$marker" >/dev/null
fi
if (cd "$out" && gh release create "$ref" -R "$GH_REPO" --verify-tag --prerelease --latest=false \
        --title "Codex CLI $version for Snow Leopard (i386)" --notes-file NOTES.md \
        "$archive" SHA256SUMS >/dev/null); then
    echo "$ref: published as a prerelease, awaiting the device checks"
else
    # A release whose upload broke off is taken down so that a rerun makes it again.
    gh release delete "$ref" -R "$GH_REPO" --yes >/dev/null 2>&1 || true
    echo "$ref: gh release create failed" >&2
    exit 1
fi
