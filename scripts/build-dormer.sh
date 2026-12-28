#!/bin/sh
# macOS arm64: sh scripts/build-dormer.sh [directory containing tabkite]
# Supply BLOOD=/path/to/blood (0.0.19) or use the verified temporary compiler.
set -eu
[ "$(uname -sm)" = 'Darwin arm64' ] || { echo 'Requires macOS on Apple Silicon' >&2; exit 1; }
scripts=$(cd "$(dirname "$0")" && pwd)
out=${1:-"$scripts/../target/release"}
mkdir -p "$out"
out=$(cd "$out" && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/tabkite-build.XXXXXX")
trap 'rm -rf "$work"' EXIT
if [ -z "${BLOOD:-}" ]; then
    curl -fsSL https://github.com/anomalyco/blood/releases/download/v0.0.19/blood-0.0.19-macos-arm64.tar.gz -o "$work/blood.tar.gz"
    (cd "$work" && echo '7cbb55dae59d7224e2d1fb1c6a204a4d360105c258f7a8a0e463637ced922128  blood.tar.gz' | shasum -a 256 -c -)
    tar xzf "$work/blood.tar.gz" -C "$work"
    BLOOD=$work/blood
fi
# Pin the source before running any upstream build step. Do not modify stock Dormer.
git clone -q --depth=1 --branch v2.0.0-preview.1 https://github.com/danielwh2/dormer.git "$work/dormer"
cd "$work/dormer"
[ "$(git rev-parse HEAD)" = 209382774cfc5d43b5ce33c20495cd19cf5f452e ] || { echo 'Unexpected Dormer revision' >&2; exit 1; }
git apply "$scripts/dormer-idle.patch"
git apply "$scripts/dormer-options.patch"
git apply "$scripts/dormer-core.patch"
git apply "$scripts/dormer-worker.patch"
git apply "$scripts/dormer-network.patch"
git apply "$scripts/dormer-events.patch"
git apply "$scripts/dormer-focus.patch"
git apply "$scripts/dormer-lifetime.patch"
git apply "$scripts/dormer-input.patch"
cp "$scripts/ephemeral-store.h" runtime/native/
xxd -i -n tabkite_selectors "$scripts/../src/browser/selectors.js" > runtime/native/tabkite-selectors.h
# Embed the document-start hook, so moving the helper needs no other files.
xxd -i -n tabkite_motion "$scripts/reduced-motion.js" > runtime/native/tabkite-motion.h
# Upstream's strip command reads the archive from this exact directory.
CARGO_TARGET_DIR="$PWD/engine/target" make kernel
mkdir -p build
MACOSX_DEPLOYMENT_TARGET=14.0 "$BLOOD" build cli.main --release -o build/dormer
{
    cat LICENSE
    printf '\n%s\n%s\n\n' 'Blood runtime (https://github.com/anomalyco/blood), under the same MIT terms as above:' \
        'Copyright (c) 2026 Anomaly'
    python3 "$scripts/licenses.py" engine/Cargo.toml scene-ffi
} >"$out/tabkite-dormer.LICENSE"
install -m 755 build/dormer "$out/tabkite-dormer"
