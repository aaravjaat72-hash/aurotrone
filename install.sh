#!/usr/bin/env bash
# One command to put job-ledger on a Hermes box: files, plugin enable, the optional core
# stop gate, the gateway service, and a plain-words doctor at the end.
#
#   ./install.sh                  # do everything it can
#   ./install.sh --dry-run        # print the plan, change nothing
#   ./install.sh --no-service     # skip the gateway service step
#   ./install.sh --no-patch       # plugin only, no core change
#
# No Docker, no new package, no paid service. Safe to run twice.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Works from the unpacked tarball (plugin/ and patches/ beside this script) and from inside
# the plugin directory itself (plugin.yaml beside it).
if [ -f "$HERE/plugin/plugin.yaml" ]; then
    PLUGIN_SRC="$HERE/plugin"
    QUICKSTART_SRC="$HERE/plugin-quickstart"
    PATCH_DIR="$HERE/patches"
elif [ -f "$HERE/plugin.yaml" ]; then
    PLUGIN_SRC="$HERE"
    QUICKSTART_SRC="$(cd "$HERE/.." && pwd)/quickstart"
    PATCH_DIR="$HERE/patches"
else
    PLUGIN_SRC="$HERE/plugin"
    QUICKSTART_SRC="$HERE/plugin-quickstart"
    PATCH_DIR="$HERE/patches"
fi
HERMES_HOME_DIR="${HERMES_HOME:-$HOME/.hermes}"
PLUGIN_DEST="$HERMES_HOME_DIR/plugins/job-ledger"
DRY_RUN=0
DO_SERVICE=1
DO_PATCH=1

for arg in "$@"; do
    case "$arg" in
        --dry-run) DRY_RUN=1 ;;
        --no-service) DO_SERVICE=0 ;;
        --no-patch) DO_PATCH=0 ;;
        -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
        *) printf 'unknown option: %s\n' "$arg" >&2; exit 2 ;;
    esac
done

say() { printf '%s\n' "$*"; }
run() {
    if [ "$DRY_RUN" = 1 ]; then say "    would run: $*"; else "$@"; fi
}

say "job-ledger setup"
say "  hermes home: $HERMES_HOME_DIR"
say ""

if [ ! -f "$PLUGIN_SRC/plugin.yaml" ]; then
    say "The plugin files are not next to this script (expected $PLUGIN_SRC/plugin.yaml)."
    say "Unpack the tarball first, then run install.sh from that folder."
    exit 1
fi

say "1. Plugin files"
run mkdir -p "$HERMES_HOME_DIR/plugins"
run rm -rf "$PLUGIN_DEST"
run cp -r "$PLUGIN_SRC" "$PLUGIN_DEST"
say "    -> $PLUGIN_DEST"
if [ -f "$QUICKSTART_SRC/plugin.yaml" ]; then
    run rm -rf "$HERMES_HOME_DIR/plugins/quickstart"
    run cp -r "$QUICKSTART_SRC" "$HERMES_HOME_DIR/plugins/quickstart"
    say "    -> $HERMES_HOME_DIR/plugins/quickstart"
fi

say "2. Enable it"
if command -v hermes >/dev/null 2>&1; then
    run hermes plugins enable job-ledger || say "    (enable failed; run: hermes plugins enable job-ledger)"
    if [ -f "$HERMES_HOME_DIR/plugins/quickstart/plugin.yaml" ]; then
        run hermes plugins enable quickstart || say "    (enable failed; run: hermes plugins enable quickstart)"
    fi
else
    say "    hermes is not on PATH here; enable it later with: hermes plugins enable job-ledger"
fi

say "3. Core stop gate (the part that stops a turn ending with work left)"
if [ "$DO_PATCH" = 0 ]; then
    say "    skipped (--no-patch)"
else
    if [ ! -d "$PATCH_DIR" ]; then
        say "    skipped: no patches/ directory beside this script"
        say "    the plugin works without it; the stop gate needs the patch series applied by hand"
    else
        checkout=""
        for candidate in "$HERE" "$HERE/hermes-agent" "$HERMES_HOME_DIR/hermes-agent" "$PWD"; do
            if [ -d "$candidate/.git" ] && [ -f "$candidate/agent/turn_stop_gates.py" ]; then
                checkout="$candidate"; break
            fi
        done
        if [ -z "$checkout" ]; then
            say "    no Hermes checkout found near this script."
            say "    apply by hand, in order: for p in $PATCH_DIR/000*.patch; do git am \"\$p\"; done"
        elif grep -q "_pre_stop_nudge" "$checkout/agent/turn_stop_gates.py" 2>/dev/null; then
            say "    already applied in $checkout"
        else
            say "    checkout: $checkout"
            run git -C "$checkout" checkout -b aurotrone-job-ledger || say "    (branch exists; continuing on it)"
            for patch in "$PATCH_DIR"/000*.patch; do
                run git -C "$checkout" am "$patch" || {
                    say "    patch conflict in $(basename "$patch")."
                    say "    undo with: git -C $checkout am --abort"
                    say "    then read the patch and apply it by hand."
                    exit 1
                }
            done
            say "    applied; restart Hermes for it to take effect"
        fi
    fi
fi

say "4. Keeping the gateway up"
if [ "$DO_SERVICE" = 0 ]; then
    say "    skipped (--no-service)"
elif command -v systemctl >/dev/null 2>&1 && systemctl --user is-system-running >/dev/null 2>&1; then
    unit="$HERMES_HOME_DIR/../.config/systemd/user/hermes-gateway.service"
    if [ -f "$unit" ]; then
        say "    systemd user unit already installed"
    elif command -v hermes >/dev/null 2>&1; then
        run hermes gateway install || say "    (install failed; run: hermes gateway install)"
    else
        say "    install it later with: hermes gateway install"
    fi
    if command -v loginctl >/dev/null 2>&1; then
        run loginctl enable-linger "$(id -un)" || say "    (linger needs root: sudo loginctl enable-linger $(id -un))"
    fi
else
    # No user systemd here (containers with tini as PID 1, for example). There is nothing to
    # enable at boot, so print the keepalive instead of pretending a service exists.
    say "    no user systemd on this box, so no unit to install."
    say "    keep it up with a keepalive loop, started once:"
    say "      nohup sh -c 'while true; do hermes gateway run; sleep 5; done' \\"
    say "        >> \"$HERMES_HOME_DIR/gateway.log\" 2>&1 &"
    say "    (survives a crash of the agent, not a reboot of the host)"
fi

say ""
say "5. Doctor"
if [ "$DRY_RUN" = 1 ]; then
    say "    would run: hermes job-ledger doctor"
elif command -v hermes >/dev/null 2>&1; then
    hermes job-ledger doctor || true
else
    say "    hermes is not on PATH; run it later with: hermes job-ledger doctor"
fi

say ""
say "Done. In chat: /job lists the work; 'check this again in 10 minutes' parks it."
say "First time on this box? Run: hermes quickstart"
