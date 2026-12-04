#!/bin/bash
# Pick the source of readers-digest-opstoil-bot's latest GitHub release, and upload to the
# package index what it lacks of that release's sdist and wheel once they are built elsewhere.
# Adapted from hyprmuse's packaging/pypi/.
#
#   packaging/pypi/publish.sh prepare OUT
#   UV_PUBLISH_TOKEN=pypi-… packaging/pypi/publish.sh upload VERSION DIST
#
# Between the two, something else builds the source with uv build, its build dependencies held
# to build-constraints.txt: packaging/pypi/Jenkinsfile does that on another node in a container
# without network, since the build runs the backend and whatever build hooks the release's
# pyproject.toml names, which must not reach the token, the trusted node or the LAN.
#
# prepare: takes the tag v<version> that the latest release names and, unless the index already
# lists both its files, requires the tag's commit to be on origin/main (so a release made at a
# commit that never reached main is never published) and writes into OUT, an absent or empty
# directory, source.tar (git archive of that commit), version (<version> and a newline) and a
# copy of build-constraints.txt from beside this script, so the pins come from main, not from
# the tag. They are hatchling and its dependencies with their hashes, regenerated with
#   echo hatchling | uv pip compile --generate-hashes --python-version 3.12 --no-header - \
#       -o packaging/pypi/build-constraints.txt
# OUT ends up empty when the index has the release. Nothing a release carries is used: whoever
# can create a release can attach files to it. Run from a clone of the repository.
#
# upload: DIST must hold readers_digest_opstoil_bot-VERSION.tar.gz and
# readers_digest_opstoil_bot-VERSION-py3-none-any.whl as regular files, not symlinks, which the
# build could point at any file on this node; the names show the commit's pyproject.toml had
# the tag's version. uv publish uploads those of them the index does not list, and nothing else in
# DIST, such as the .gitignore uv build writes there. Files it lists are
# skipped rather than sent: a rebuild may differ from the upload by its tools' versions, and uv
# publish fails on a name the index holds with another hash. Reads UV_PUBLISH_TOKEN.
#
# Only the latest release is looked at: a release superseded before its upload succeeded is
# never uploaded, the newer one is.
#
# Both read UV_PUBLISH_URL and UV_PUBLISH_CHECK_URL from the environment, defaulting here to
# PyPI's upload API and simple index; set them to TestPyPI's, https://test.pypi.org/legacy/
# and https://test.pypi.org/simple/, to try a run without touching PyPI. Each fails with a
# message on standard error: prepare when the latest release cannot be found, its tag is not
# v<digits>(.<digits>)* or not on main, OUT holds a file or the index cannot be read; upload
# when DIST lacks a file or holds a symlink by its name, the index cannot be read or uv
# publish fails. Needs bash, curl, git and, for upload, uv.
set -euo pipefail

usage() {
    echo "usage: $0 prepare OUT | upload VERSION DIST" >&2
    exit 2
}

export UV_PUBLISH_URL=${UV_PUBLISH_URL:-https://upload.pypi.org/legacy/}
export UV_PUBLISH_CHECK_URL=${UV_PUBLISH_CHECK_URL:-https://pypi.org/simple/}

repo_url=https://github.com/DavidSiegl/readers-digest-opstoil-bot
constraints=$(dirname "$0")/build-constraints.txt
# The name the index files the project under (PEP 503); the files carry it with underscores.
project=readers-digest-opstoil-bot

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# Sets wheel and sdist to the file names of release $1.
release_files() {
    wheel=readers_digest_opstoil_bot-$1-py3-none-any.whl
    sdist=readers_digest_opstoil_bot-$1.tar.gz
}

# Reads the index's file list for the project into $work/index.html; empty before its first
# upload (404). listed NAME then tells whether the index has a file of that name.
read_index() {
    local status
    status=$(curl -sSL -o "$work/index.html" -w '%{http_code}' "${UV_PUBLISH_CHECK_URL%/}/$project/") \
        || { echo "$0: could not read ${UV_PUBLISH_CHECK_URL%/}/$project/" >&2; exit 1; }
    case $status in
        200) ;;
        404) : > "$work/index.html" ;;
        *) echo "$0: ${UV_PUBLISH_CHECK_URL%/}/$project/ answered HTTP $status" >&2; exit 1 ;;
    esac
}
listed() { grep -qF ">$1<" "$work/index.html"; }

prepare() {
    local out=$1 location version tag commit
    mkdir -p "$out" || { echo "$0: could not create $out" >&2; exit 1; }
    [ -z "$(ls -A "$out")" ] || { echo "$0: $out is not empty" >&2; exit 1; }

    # GitHub redirects releases/latest to releases/tag/v<version>.
    location=$(curl -fsS -o /dev/null -w '%{redirect_url}' "$repo_url/releases/latest") \
        || { echo "$0: could not ask $repo_url for its latest release" >&2; exit 1; }
    [[ $location == */tag/v* ]] \
        || { echo "$0: $repo_url/releases/latest redirects to '$location', not to a release tag" >&2; exit 1; }
    version=${location##*/tag/v}
    [[ $version =~ ^[0-9]+(\.[0-9]+)*$ ]] \
        || { echo "$0: the latest release's tag v$version is not v<version>" >&2; exit 1; }
    tag=v$version
    release_files "$version"

    read_index
    if listed "$wheel" && listed "$sdist"; then
        echo "the index already has $tag"
        return
    fi

    # The tag's commit, resolved once, so a tag moved after the check cannot change what is built.
    git fetch --quiet origin "+refs/heads/main:refs/remotes/origin/main" "+refs/tags/$tag:refs/tags/$tag" \
        || { echo "$0: could not fetch main and $tag from origin" >&2; exit 1; }
    commit=$(git rev-parse --verify "refs/tags/$tag^{commit}") \
        || { echo "$0: $tag names no commit" >&2; exit 1; }
    git merge-base --is-ancestor "$commit" refs/remotes/origin/main \
        || { echo "$0: $tag is at $commit, which is not on main; not publishing it" >&2; exit 1; }

    git archive --format=tar -o "$out/source.tar" "$commit" \
        || { echo "$0: could not export $commit" >&2; exit 1; }
    cp "$constraints" "$out/build-constraints.txt" || { echo "$0: could not copy $constraints" >&2; exit 1; }
    echo "$version" > "$out/version" || { echo "$0: could not write $out/version" >&2; exit 1; }
    echo "prepared $tag ($commit) in $out"
}

upload() {
    local version=$1 dist=$2 f
    local -a files=()
    release_files "$version"
    for f in "$wheel" "$sdist"; do
        if [ ! -f "$dist/$f" ] || [ -L "$dist/$f" ]; then
            echo "$0: $dist has no regular file $f" >&2
            exit 1
        fi
    done

    read_index
    for f in "$wheel" "$sdist"; do
        if listed "$f"; then
            echo "the index already has $f"
        else
            files+=("$dist/$f")
        fi
    done
    if [ ${#files[@]} -eq 0 ]; then
        echo "nothing to upload"
        return
    fi
    uv publish "${files[@]}" || { echo "$0: uv publish failed" >&2; exit 1; }
    echo "uploaded ${files[*]##*/}"
}

case ${1-} in
    prepare) [ $# -eq 2 ] || usage; prepare "$2" ;;
    upload) [ $# -eq 3 ] || usage; upload "$2" "$3" ;;
    *) usage ;;
esac
