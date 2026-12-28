#!/bin/sh
# Build dist/tabkite-macos-arm64.tar.gz and its checksum from a clean checkout.
set -eu
cd "$(dirname "$0")/.."
[ -z "$(git status --porcelain)" ] || { echo 'Commit or stash changes first' >&2; exit 1; }
name=tabkite-macos-arm64
work=$(mktemp -d "${TMPDIR:-/tmp}/tabkite-release.XXXXXX")
trap 'rm -rf "$work"' EXIT
out=$work/$name
mkdir "$out"

# Do not ship the builder's home directory in panic messages.
export MACOSX_DEPLOYMENT_TARGET=14.0
CARGO_TARGET_DIR="$work/target" RUSTFLAGS="--remap-path-prefix=$HOME=/build" \
    cargo build --release --locked
install -m 755 "$work/target/release/tabkite" "$out/"
sh scripts/build-dormer.sh "$out"
cp LICENSE "$out/"
mkdir "$out/playwright"
install -m 644 playwright/*.cjs "$out/playwright/"
{
    echo "Third-party software in tabkite. See tabkite-dormer.LICENSE for the helper."
    echo
    python3 scripts/licenses.py Cargo.toml tabkite
} >"$out/THIRD-PARTY-LICENSES"

for bin in tabkite tabkite-dormer; do
    codesign --verify --strict "$out/$bin"
    if strings -a "$out/$bin" | grep -F "$HOME"; then
        echo "$bin contains a local path" >&2
        exit 1
    fi
done

mkdir -p dist
COPYFILE_DISABLE=1 tar --no-xattrs --uid 0 --gid 0 --uname '' --gname '' \
    -czf "dist/$name.tar.gz" -C "$work" "$name"
(cd dist && shasum -a 256 "$name.tar.gz" | tee "$name.tar.gz.sha256")
