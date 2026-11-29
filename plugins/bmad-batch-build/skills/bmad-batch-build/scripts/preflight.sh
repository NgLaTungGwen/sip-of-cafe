#!/usr/bin/env bash
# usage: preflight.sh <root>
#
# The checks before anything of a run is created (SKILL.md section 4, step
# 0), one line each:
#   docker ok|DOWN|skip                Docker, when the worktrees' test
#                                      databases are made in a container
#   postgres ok|DOWN|skip <host:port>  the test database's server; skip says why
#   vitest ok|BROKEN|none ...          check-test-env.sh
#
# Docker and Postgres are checked only when the project gets per-worktree test
# databases (lib-db.sh db_mode: hive, or a profile with database.per_worktree
# on). hive's Postgres is at 127.0.0.1:55432; a profiled project's comes from
# its DATABASE_URL in .env. A run that started with Docker down once stalled
# for nearly five hours.
#
# Exits 1 when a line says DOWN or BROKEN, else 0.
set -u
root=${1:?usage: preflight.sh <root>}
root=${root//\\//}
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$here/lib-profile.sh"
. "$here/lib-db.sh"
fail=0

mode=$(db_mode "$root")
if [ "$mode" = none ]; then
  echo "docker skip"
  if grep -q '^DATABASE_URL=postgres' "$root/.env" 2>/dev/null; then
    echo "postgres skip (the profile turns database.per_worktree off: the test suite may need the database running)"
  else
    echo "postgres skip (no per-worktree test database)"
  fi
else
  if docker info --format '{{.ServerVersion}}' >/dev/null 2>&1; then echo "docker ok"; else echo "docker DOWN"; fail=1; fi
  if [ "$mode" = hive ]; then
    host=127.0.0.1 port=55432
  else
    # DATABASE_URL=postgres://<user>@<host>:<port>/<db>?<query>: drop the
    # query (it may hold an @), then the user part ends at the last @ (a
    # password may hold a /), and the host and port at the next /.
    url=$(grep -m1 -E '^DATABASE_URL=postgres(ql)?://' "$root/.env" | tr -d '\r')
    url=${url#*://}; url=${url%%[?#]*}
    hp=${url##*@}; hp=${hp%%/*}
    case $hp in
      \[*\]:*) host=${hp%%]*}; host=${host#[}; port=${hp##*]:} ;;   # [::1]:5432
      \[*\]) host=${hp#[}; host=${host%]}; port=5432 ;;
      *:*) host=${hp%%:*} port=${hp##*:} ;;
      *) host=$hp port=5432 ;;
    esac
  fi
  if [ -z "$host" ]; then
    echo "postgres skip (DATABASE_URL names no host: a local socket, not checked)"
  elif [ -n "$PROFILE_PY" ] && "$PROFILE_PY" -c "import socket,sys; socket.create_connection((sys.argv[1], int(sys.argv[2])), 3).close()" "$host" "$port" 2>/dev/null; then
    echo "postgres ok $host:$port"
  else
    echo "postgres DOWN $host:$port"; fail=1
  fi
fi

bash "$here/check-test-env.sh" "$root" || fail=1
exit "$fail"
