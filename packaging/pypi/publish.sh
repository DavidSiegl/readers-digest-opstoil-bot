#!/bin/bash
# Build readers-digest-opstoil-bot's latest GitHub release from source and upload to the package
# index what the index lacks of its sdist and wheel. Adapted from hyprmuse's packaging/pypi/.
#
#   packaging/pypi/publish.sh build OUT     no token in its environment or any ancestor's
#   UV_PUBLISH_TOKEN=pypi-… packaging/pypi/publish.sh upload OUT
#
# build: takes the tag v<version> that the latest release names, requires its commit to be on
# origin/main (so a release made at a commit that never reached main is never published), and
# leaves in OUT, an absent or empty directory, the files of that release the index does not
# list yet. OUT ends up empty when it lists both. Otherwise the commit is built with uv build in
# a scratch directory, the build must be readers_digest_opstoil_bot-<version>.tar.gz and
# readers_digest_opstoil_bot-<version>-py3-none-any.whl (so the commit's pyproject.toml has the
# tag's version), and the files the index already has are dropped: a rebuild may differ from
# the upload by its tools' versions, and uv publish fails on a name the index holds with
# another hash. Nothing a release carries is uploaded: whoever can create a release can attach
# files to it. Run from a clone of the repository. Refuses to run with UV_PUBLISH_TOKEN set,
# since uv build runs the build backend and its dependencies, fetched unpinned; the token must
# not be in an ancestor's environment either, which a child reads through /proc, so the caller
# runs build and upload as separate processes (packaging/pypi/Jenkinsfile: two sh steps).
#
# upload: uv publish of each file in OUT; nothing when OUT is empty. Reads UV_PUBLISH_TOKEN.
#
# Only the latest release is looked at: a release superseded before its upload succeeded is
# never uploaded, the newer one is.
#
# Both read UV_PUBLISH_URL and UV_PUBLISH_CHECK_URL from the environment, defaulting here to
# PyPI's upload API and simple index; packaging/pypi/Jenkinsfile sets them while it uploads to
# TestPyPI. Each fails with a message on standard error: build when the latest release cannot
# be found, its tag is not on main, OUT holds a file, the index cannot be read, or the build
# fails or gives other files; upload when uv publish fails. Needs bash, curl, git, tar and uv.
set -euo pipefail

usage() {
    echo "usage: $0 build OUT | upload OUT" >&2
    exit 2
}
[ $# -eq 2 ] || usage
out=$2

export UV_PUBLISH_URL=${UV_PUBLISH_URL:-https://upload.pypi.org/legacy/}
export UV_PUBLISH_CHECK_URL=${UV_PUBLISH_CHECK_URL:-https://pypi.org/simple/}

case $1 in
    upload)
        shopt -s nullglob
        files=("$out"/*)
        if [ ${#files[@]} -eq 0 ]; then
            echo "nothing to upload"
            exit 0
        fi
        uv publish "${files[@]}" || { echo "$0: uv publish failed" >&2; exit 1; }
        echo "uploaded ${files[*]##*/}"
        exit 0 ;;
    build) ;;
    *) usage ;;
esac

[ -z "${UV_PUBLISH_TOKEN+set}" ] || { echo "$0: build must not run with UV_PUBLISH_TOKEN set" >&2; exit 1; }
mkdir -p "$out" || { echo "$0: could not create $out" >&2; exit 1; }
[ -z "$(ls -A "$out")" ] || { echo "$0: $out is not empty" >&2; exit 1; }

repo_url=https://github.com/DavidSiegl/readers-digest-opstoil-bot
# The name the index files the project under (PEP 503); the files carry it with underscores.
project=readers-digest-opstoil-bot

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# GitHub redirects releases/latest to releases/tag/v<version>.
location=$(curl -fsS -o /dev/null -w '%{redirect_url}' "$repo_url/releases/latest") \
    || { echo "$0: could not ask $repo_url for its latest release" >&2; exit 1; }
[[ $location == */tag/v* ]] \
    || { echo "$0: $repo_url/releases/latest redirects to '$location', not to a release tag" >&2; exit 1; }
version=${location##*/tag/v}
tag=v$version
wheel=readers_digest_opstoil_bot-$version-py3-none-any.whl
sdist=readers_digest_opstoil_bot-$version.tar.gz

# The files the index lists for the project; none before its first upload (404).
status=$(curl -sSL -o "$work/index.html" -w '%{http_code}' "${UV_PUBLISH_CHECK_URL%/}/$project/") \
    || { echo "$0: could not read ${UV_PUBLISH_CHECK_URL%/}/$project/" >&2; exit 1; }
case $status in
    200) ;;
    404) : > "$work/index.html" ;;
    *) echo "$0: ${UV_PUBLISH_CHECK_URL%/}/$project/ answered HTTP $status" >&2; exit 1 ;;
esac
listed() { grep -qF ">$1<" "$work/index.html"; }
if listed "$wheel" && listed "$sdist"; then
    echo "the index already has $tag"
    exit 0
fi

# The tag's commit, resolved once, so a tag moved after the check cannot change what is built.
git fetch --quiet origin "+refs/heads/main:refs/remotes/origin/main" "+refs/tags/$tag:refs/tags/$tag" \
    || { echo "$0: could not fetch main and $tag from origin" >&2; exit 1; }
commit=$(git rev-parse --verify "refs/tags/$tag^{commit}") \
    || { echo "$0: $tag names no commit" >&2; exit 1; }
git merge-base --is-ancestor "$commit" refs/remotes/origin/main \
    || { echo "$0: $tag is at $commit, which is not on main; not publishing it" >&2; exit 1; }

mkdir "$work/src"
git archive "$commit" | tar -x -C "$work/src" || { echo "$0: could not export $commit" >&2; exit 1; }
uv build --quiet --out-dir "$work/dist" "$work/src" || { echo "$0: uv build failed for $tag" >&2; exit 1; }
built=$(cd "$work/dist" && LC_ALL=C ls)
want=$(printf '%s\n' "$wheel" "$sdist")
[ "$built" = "$want" ] || { echo "$0: building $tag gave $(echo "$built" | tr '\n' ' '), not $(echo "$want" | tr '\n' ' ')" >&2; exit 1; }

for f in "$wheel" "$sdist"; do
    if listed "$f"; then
        echo "the index already has $f"
    else
        cp "$work/dist/$f" "$out/" || { echo "$0: could not copy $f to $out" >&2; exit 1; }
    fi
done
echo "built $tag into $out"
