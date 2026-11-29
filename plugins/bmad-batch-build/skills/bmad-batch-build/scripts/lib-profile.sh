# Sourced by the scripts that build, test and install: reads the project
# profile (profile.py). profile_get <root or worktree> <key> prints the value
# and returns 0, or returns 1 when there is no profile or no such key.
# profile_eff does the same, but reads a project without a profile as the
# profile detect would draft for it, so install, merge, test and verify run
# the same generic commands with or without one.
# The first Python 3 that runs: python3 can be the Windows Store stub, and
# python can be missing (macOS) or Python 2. A stub ahead of a real Python made
# every profile read fail, and the project's profile was ignored.
PROFILE_PY=""
for _c in python3 python py; do
  command -v "$_c" >/dev/null 2>&1 && "$_c" -c 'import sys; sys.exit(sys.version_info[0] < 3)' 2>/dev/null && { PROFILE_PY=$_c; break; }
done
unset _c
profile_get() {
  [ -n "$PROFILE_PY" ] || return 1
  local out
  out=$("$PROFILE_PY" "$(dirname "${BASH_SOURCE[0]}")/profile.py" get "$1" "$2" 2>/dev/null) || return 1
  # Python on Windows ends lines with \r\n.
  printf '%s\n' "$out" | tr -d '\r'
}

profile_eff() {
  [ -n "$PROFILE_PY" ] || return 1
  local out
  out=$("$PROFILE_PY" "$(dirname "${BASH_SOURCE[0]}")/profile.py" get "$1" "$2" --detect 2>/dev/null) || return 1
  printf '%s\n' "$out" | tr -d '\r'
}

# base_ref <root or worktree>: the revision a run branches from and compares
# against: origin/<base>, or plain <base> in a repository without that remote
# branch (no origin at all, or a branch never pushed).
base_ref() {
  local b
  b=$(profile_get "$1" base || echo main)
  if git -C "$1" rev-parse --verify --quiet "origin/$b" >/dev/null 2>&1; then
    echo "origin/$b"
  else
    echo "$b"
  fi
}
