#!/bin/sh

fail() {
    printf 'Captain Barbossa install: %s\n' "$1" >&2
    exit 1
}

# Called last so a truncated curl | sh download runs nothing.
main() {
    if command -v uv >/dev/null 2>&1; then
        uv_bin=uv
    else
        command -v curl >/dev/null 2>&1 || fail 'curl is required to download uv.'
        [ -n "${HOME:-}" ] || fail 'HOME must be set to install uv.'
        uv_dir=$HOME/.local/bin
        uv_installer=$(mktemp "${TMPDIR:-/tmp}/captain-uv.XXXXXXXX") || fail 'Could not create a temporary file.'
        trap 'rm -f "$uv_installer"' 0
        trap 'exit 1' HUP INT TERM
        curl -LsSf -o "$uv_installer" https://astral.sh/uv/install.sh || fail 'Could not download the uv installer.'
        UV_INSTALL_DIR="$uv_dir" sh "$uv_installer" || fail 'The uv installer failed.'
        uv_bin=$uv_dir/uv
        [ -x "$uv_bin" ] || fail "The uv installer did not create $uv_bin."
    fi

    "$uv_bin" tool install --upgrade captain-barbossa || fail 'Could not install or upgrade captain-barbossa with uv.'
    tool_bin=$("$uv_bin" tool dir --bin) || fail 'Could not find the uv tool bin directory.'
    [ -n "$tool_bin" ] && [ -x "$tool_bin/captain" ] || fail 'uv did not install the captain executable.'

    if [ "$(command -v captain)" != "$tool_bin/captain" ]; then
        "$uv_bin" tool update-shell || fail "Could not configure PATH. Add $tool_bin to PATH manually."
        printf 'Installed captain. Open a new terminal to pick up PATH changes.\n'
        printf 'If needed, put %s first on your PATH.\n' "$tool_bin"
    else
        printf 'Installed captain. Run captain --version to check it.\n'
    fi
}

main "$@"
