#!/bin/bash
# `rebecca-node` for a container without Docker or systemd (installed as /usr/local/bin/rebecca-node).
#
# The Rebecca panel has two buttons on a node, "Restart service" and "Update service". The node
# carries them out by looking for a command called rebecca-node (in PATH, then in /usr/local/bin)
# and running `rebecca-node restart -n` or `rebecca-node update [--version V | --dev]`. Without
# the command the panel shows "unable to locate rebecca-node CLI on this host". The real one drives
# Docker or systemd; this one maps the same words onto supervisord, the way fake_systemctl.sh does.
#
#   restart, up, down, status, version, logs   work on the node program of supervisord
#   update, core-update, install, uninstall, edit, script-*
#                                              change the node itself; here the node is part of the
#                                              container image, so they only say what to do instead
#
# The node starts this command and does not wait for it or read what it prints, so everything that
# matters is also written to the container's output (the Railway deploy log) and to LOG.

PROGRAM=rebecca-node
SOCK=/run/supervisord.sock
LOG=/var/log/rebecca-node-cli.log
NODE_VERSION_FILE=/opt/rebecca/node/VERSION
XRAY_BIN=/opt/rebecca/xray/xray

ORIG=("$@")
COMMAND=${1:-help}
[ $# -gt 0 ] && shift

log() {
    echo "[$(date '+%F %T')] $*" >> "$LOG" 2>/dev/null
    # the log lives on the container's disk: keep it small
    if [ "$(stat -c %s "$LOG" 2>/dev/null || echo 0)" -gt 131072 ]; then
        tail -n 300 "$LOG" > "$LOG.tmp" 2>/dev/null && mv "$LOG.tmp" "$LOG"
    fi
    echo "$*"
    # Started by the node, nobody reads the output above. supervisord is PID 1 and its output is
    # what the platform shows as the container's log, so say it there too.
    [ -t 1 ] || echo "[rebecca-node cli] $*" > /proc/1/fd/1 2>/dev/null
}

usage() {
    cat <<'EOF'
Usage: rebecca-node COMMAND

Commands (this container has no Docker or systemd; they act on supervisord):
  restart [-n]   restart the node (-n: accepted, nothing is followed)
  up             start the node
  down           stop the node (it stays stopped until `up` or the next deploy)
  status         show whether the node runs, its versions and port
  version        show the node and Xray versions
  logs           say where the node's log is
  update, core-update, install, uninstall, edit, script-install, script-update, script-uninstall
                 not possible here: the node is part of the container image
  help           show this message
EOF
}

version_line() {
    local node xray
    node=$(cat "$NODE_VERSION_FILE" 2>/dev/null) || node=unknown
    xray=$("$XRAY_BIN" version 2>/dev/null | head -n 1 | awk '{print $2}')
    echo "node ${node}, Xray ${xray:-unknown}"
}

# supervisord's answer for the node program; sets SUP_OUT and returns 1 if the node is not a
# program of this container (XRAY_PANEL is not rebecca) or supervisord cannot be asked.
ask() {
    SUP_OUT=$(supervisorctl status "$PROGRAM" 2>&1)
    case "$SUP_OUT" in
        *"ERROR (no such"*|*"refused connection"*|*"no such file"*|*"error:"*) return 1 ;;
    esac
    return 0
}

need_node() {
    ask && return 0
    log "rebecca-node: the node is not running as a program here (XRAY_PANEL is not 'rebecca', or supervisord is not reachable): ${SUP_OUT}"
    exit 1
}

cannot_change() {
    log "'rebecca-node ${ORIG[*]}' cannot change this node: it is built into the container image ($(version_line)). To use another version, deploy the service again from a build whose REBECCA_NODE_VERSION is that version. To only restart it, use 'rebecca-node restart'."
    exit 1
}

# restart, up and down are often asked by the node itself, which they stop or restart: let the
# caller go first, and wait a moment so that the node can still answer the panel.
# At a terminal there is nobody to hurry, and the output is wanted.
detach_unless_terminal() {
    if [ ! -t 1 ] && [ -z "$REBECCA_NODE_CLI_DETACHED" ]; then
        REBECCA_NODE_CLI_DETACHED=1 setsid "$0" "${ORIG[@]}" </dev/null >/dev/null 2>&1 &
        exit 0
    fi
    [ -z "$REBECCA_NODE_CLI_DETACHED" ] || sleep 2
}

case "$COMMAND" in
    restart)
        need_node
        detach_unless_terminal
        log "restarting rebecca-node"
        supervisorctl restart "$PROGRAM" >> "$LOG" 2>&1
        rc=$?
        [ -t 1 ] && supervisorctl status "$PROGRAM"
        exit $rc ;;
    up|start)
        need_node
        detach_unless_terminal
        log "starting rebecca-node"
        supervisorctl start "$PROGRAM" >> "$LOG" 2>&1
        exit $? ;;
    down|stop)
        need_node
        detach_unless_terminal
        log "stopping rebecca-node"
        supervisorctl stop "$PROGRAM" >> "$LOG" 2>&1
        exit $? ;;
    status)
        need_node
        echo "$SUP_OUT"
        echo "$(version_line)"
        port=${SERVICE_PORT:-${REBECCA_NODE_PORT:-62050}}
        [[ $port =~ ^[0-9]+$ ]] && echo "port: $port"
        exit 0 ;;
    version|-v|--version)
        version_line
        exit 0 ;;
    logs)
        echo "The node writes its log to the container's output: Railway > Deployments > View logs (Fly.io: 'fly logs'). Lines of this command are in $LOG."
        exit 0 ;;
    update|core-update|install|uninstall|edit|script-install|script-update|script-uninstall)
        cannot_change ;;
    help|-h|--help)
        usage
        exit 0 ;;
    *)
        echo "rebecca-node: unknown command '$COMMAND'" >&2
        usage >&2
        exit 1 ;;
esac
