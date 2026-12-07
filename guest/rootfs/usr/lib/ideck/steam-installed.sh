# shellcheck shell=bash
# Sourced by ideck-steam-launch.
#
#   steam_installed STEAMROOT STATE_FILE
#
# True if the native ARM64 Steam client is installed in full: the conditions
# of is_installed() in steam_bootstrap.py, without starting Python. On a slow
# CI machine Python's start and that script's imports were most of the 2 s
# between the start of ideck-steam.service and Steam's first line.
#
# It only ever says yes where is_installed() does (a test compares the two).
# When it says no, the launcher asks steam_bootstrap.py --check before it
# installs anything.
steam_installed() {
    local exe="$1/steamrtarm64/steam" state header
    [ -f "$exe" ] && [ -x "$exe" ] && [ ! -L "$1/steamrt64" ] && [ -r "$2" ] || return 1
    # An ELF file (7f 45 4c 46), little-endian (byte 5 is 01), for AArch64
    # (e_machine, bytes 18 and 19: b7 00).
    header=$(od -An -tx1 -w20 -N20 "$exe" 2>/dev/null) || return 1
    [[ $header == ' 7f 45 4c 46 '??' 01 '*' b7 00' ]] || return 1
    # As json.dumps writes it (steam_bootstrap.py, write_state).
    state=$(< "$2")
    [[ $state == *'"status": "installed"'* && $state == *'"mode": "full"'* ]]
}
