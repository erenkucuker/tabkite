#!/bin/sh
# curl -fsSL https://raw.githubusercontent.com/erenkucuker/tabkite/main/scripts/install.sh | sh
# TABKITE_VERSION=v0.3.0 picks a release. TABKITE_INSTALL_DIR defaults to ~/.local/bin.
set -eu

main() {
    fail() { echo "tabkite: $1" >&2; exit 1; }
    [ "$(uname -s)" = Darwin ] || fail 'macOS is required'
    # Rosetta reports x86_64, so ask the hardware.
    [ "$(sysctl -n hw.optional.arm64 2>/dev/null)" = 1 ] || fail 'an Apple Silicon Mac is required'
    [ "$(sw_vers -productVersion | cut -d. -f1)" -ge 14 ] || fail 'macOS 14 or later is required'

    name=tabkite-macos-arm64
    releases=https://github.com/erenkucuker/tabkite/releases
    if [ -n "${TABKITE_VERSION:-}" ]; then
        url=$releases/download/$TABKITE_VERSION
    else
        url=$releases/latest/download
    fi
    dir=${TABKITE_INSTALL_DIR:-$HOME/.local/bin}

    work=$(mktemp -d "${TMPDIR:-/tmp}/tabkite-install.XXXXXX")
    trap 'rm -rf "$work"' EXIT
    curl -fsSL --proto '=https' "$url/$name.tar.gz" -o "$work/$name.tar.gz"
    curl -fsSL --proto '=https' "$url/$name.tar.gz.sha256" -o "$work/$name.tar.gz.sha256"
    (cd "$work" && shasum -a 256 -c "$name.tar.gz.sha256" >/dev/null) || fail 'checksum mismatch'
    tar xzf "$work/$name.tar.gz" -C "$work"

    mkdir -p "$dir"
    dir=$(cd "$dir" && pwd)
    docs=$dir/../share/tabkite
    mkdir -p "$docs"
    for bin in tabkite-dormer tabkite; do
        # Rename into place so a running copy keeps its own file.
        install -m 755 "$work/$name/$bin" "$dir/.$bin.new"
        mv -f "$dir/.$bin.new" "$dir/$bin"
    done
    install -m 644 "$work/$name/LICENSE" "$work/$name/THIRD-PARTY-LICENSES" \
        "$work/$name/tabkite-dormer.LICENSE" "$docs/"

    if [ -d "$work/$name/playwright" ]; then
        mkdir -p "$docs/playwright"
        install -m 644 "$work/$name/playwright/"*.cjs "$docs/playwright/"
    fi

    echo "Installed $("$dir/tabkite" --version) in $dir"
    case ":$PATH:" in
        *":$dir:"*) ;;
        *) echo "Add it to your PATH: export PATH=\"$dir:\$PATH\"" ;;
    esac
}

# Nothing runs until the whole script has downloaded.
main
