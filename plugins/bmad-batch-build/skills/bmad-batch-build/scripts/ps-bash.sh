#!/usr/bin/env bash
# Runs a bash command read from stdin, for a session that has PowerShell and
# no Bash tool (Claude Code on Windows can be set up that way):
#
#   @'
#   <the bash command, exactly as written>
#   '@ | bash "<skill>/scripts/ps-bash.sh"
#
# A PowerShell verbatim here-string passes every character as is, so the
# command needs none of the '' quoting `bash -c '...'` does, and Windows
# PowerShell 5.1 cannot strip its double quotes the way it does from a native
# command's arguments. This removes what PowerShell adds on the way (a byte
# order mark and \r line ends) and runs the rest; its exit code is the
# command's. The command's own stdin is empty. guard.py still reads every
# line of the here-string.
set -uo pipefail
cmd=$(cat)
cmd=${cmd#$'\xEF\xBB\xBF'}
cmd=${cmd//$'\r'/}
[ -n "${cmd//[[:space:]]/}" ] || { echo "ps-bash.sh: no command on stdin" >&2; exit 2; }
exec bash -c "$cmd" < /dev/null
