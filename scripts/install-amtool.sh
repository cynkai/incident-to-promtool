#!/usr/bin/env bash
set -euo pipefail

fail() {
    printf 'install-amtool: %s\n' "$*" >&2
    exit 1
}

if [[ $# -lt 2 || $# -gt 3 || -z ${2:-} || ( $# -eq 3 && $3 != --with-alertmanager ) ]]; then
    printf 'Usage: bash scripts/install-amtool.sh VERSION DESTINATION_DIR [--with-alertmanager]\n' >&2
    exit 2
fi

version=$1
destination=$2
case "$version" in
    0.28.1) sha256=5ac7ab5e4b8ee5ce4d8fb0988f9cb275efcc3f181b4b408179fafee121693311 ;;
    0.35.1) sha256=626bb9ae4486e14044705a6d6a0394f2ad8e3bf40df918f18f15b3d3775aa069 ;;
    *) fail "unsupported amtool version '$version' (choose 0.28.1 or 0.35.1 without a v prefix)" ;;
esac

platform=$(uname -s)
architecture=$(uname -m)
if [[ $platform != Linux || $architecture != x86_64 ]]; then
    fail "unsupported platform '$platform $architecture' (requires Linux x86_64)"
fi

for tool in curl sha256sum tar mktemp install; do
    command -v "$tool" >/dev/null || fail "required command not found: $tool"
done

temporary=$(mktemp -d) || fail "could not make a temporary download directory"
staged=
tools_stage=
cleanup() {
    if [[ -n $staged ]]; then
        rm -f -- "$staged"
    fi
    if [[ -n $tools_stage ]]; then
        rm -rf -- "$tools_stage"
    fi
    rm -rf -- "$temporary"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

asset="alertmanager-${version}.linux-amd64"
archive="$temporary/amtool.tar.gz"
url="https://github.com/prometheus/alertmanager/releases/download/v${version}/${asset}.tar.gz"
curl --disable --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
    --connect-timeout 10 --max-time 120 --retry 3 --output "$archive" "$url" \
    || fail "could not download official Alertmanager release v$version"

if ! (cd -- "$temporary" && printf '%s  amtool.tar.gz\n' "$sha256" | sha256sum --check --status); then
    fail "SHA-256 verification failed for the Alertmanager v$version archive"
fi

members=("$asset/amtool")
if [[ ${3:-} == --with-alertmanager ]]; then
    members+=("$asset/alertmanager")
fi
tar --extract --gzip --file "$archive" --directory "$temporary" --strip-components=1 -- "${members[@]}" \
    || fail "could not extract binaries from the verified Alertmanager release archive"
if [[ ${3:-} == --with-alertmanager ]]; then
    # Publish the matched binaries together in a new or empty directory.
    parent=$(dirname -- "$destination")
    mkdir -p -- "$parent"
    tools_stage=$(mktemp -d -- "$parent/.alertmanager-tools.XXXXXXXX")
    install -m 0755 -- "$temporary/amtool" "$temporary/alertmanager" "$tools_stage/"
    mv -T -- "$tools_stage" "$destination" || fail "could not install the tool pair into '$destination'"
    tools_stage=
    exit 0
fi
mkdir -p -- "$destination" || fail "could not create destination directory '$destination'"
staged=$(mktemp -- "${destination%/}/.amtool.XXXXXXXX") || fail "could not stage amtool in '$destination'"
install -m 0755 -- "$temporary/amtool" "$staged" || fail "could not prepare the amtool executable"
mv -fT -- "$staged" "$destination/amtool" || fail "could not install amtool in '$destination'"
