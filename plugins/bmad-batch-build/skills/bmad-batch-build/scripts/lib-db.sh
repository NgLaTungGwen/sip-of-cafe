# Sourced, after lib-profile.sh, by prepare-worktree.sh, remove-worktree.sh and
# db-template.sh: the private test database every worktree gets.
#
# Two modes. A project with no profile ("hive") gets the defaults in db_conf
# below: Postgres in the hive-postgres container at 127.0.0.1:55432, a suite
# that appends _test to the database in .env and creates, migrates and seeds
# it itself, and that layout's grants. A project with a profile ("profile")
# names its own in "database" (see profile.py); a key it leaves out gets the
# default only where db_conf gives one for every mode. Anything else, a
# project with no postgres DATABASE_URL among them, is "none": nothing here
# runs and no docker call is made.

# db_ident <text>: a database name part, lower case [a-z0-9_].
db_ident() { printf '%s' "$1" | tr -c 'a-zA-Z0-9\n' '_' | tr 'A-Z' 'a-z'; }

# db_mode <root>: hive, profile or none.
db_mode() {
  grep -q '^DATABASE_URL=postgres' "$1/.env" 2>/dev/null || { echo none; return; }
  if ! profile_get "$1" base > /dev/null; then
    echo hive
  elif profile_get "$1" database > /dev/null && [ "$(profile_get "$1" database.per_worktree)" != False ]; then
    echo profile
  else
    echo none
  fi
}

# db_conf <root> <mode> <key>: one database setting, the profile's
# database.<key> in profile mode, else the default (empty for none). Returns 2,
# printing nothing, for a host or port that could not go into a URL as is.
db_conf() {
  local v=""
  if [ "$2" = profile ] && v=$(profile_get "$1" "database.$3"); then
    case $3 in
      host) case $v in ''|*[!A-Za-z0-9._:-]*) echo "database.host \"$v\" is not a host name or address (IPv6 without brackets)" >&2; return 2 ;; esac ;;
      port) case $v in ''|*[!0-9]*) echo "database.port \"$v\" is not a port number" >&2; return 2 ;; esac ;;
    esac
    printf '%s\n' "$v"
    return 0
  fi
  case $2:$3 in
    *:test_prefix) echo hive_pb ;;
    *:container) echo hive-postgres ;;
    hive:host) echo 127.0.0.1 ;;
    hive:port) echo 55432 ;;
    hive:test_suffix) echo _test ;;
    hive:template_sql) echo 'GRANT CREATE, USAGE ON SCHEMA public TO hive_owner; GRANT USAGE ON SCHEMA public TO hive_app; ALTER DEFAULT PRIVILEGES FOR ROLE hive_owner IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO hive_app; ALTER DEFAULT PRIVILEGES FOR ROLE hive_owner IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO hive_app' ;;
    # CREATE DATABASE ... TEMPLATE copies schema grants, not the database's own.
    hive:clone_sql) echo 'GRANT CONNECT ON DATABASE {db} TO hive_owner, hive_app' ;;
  esac
}

# db_name <root> <mode> <part>: a private database of this skill,
# <test_prefix>_<part>, made safe as an identifier.
db_name() { echo "$(db_ident "$(db_conf "$1" "$2" test_prefix)")_$(db_ident "$3")"; }

# db_server <root> <mode>: "<host>|<port>" of the test databases' server: the
# configured host and port (db_conf), each one not configured taken from the
# DATABASE_URL in .env. The host is empty for a URL that names none (a local
# socket). Returns 2 when the configuration is not valid.
db_server() {
  local host port url hp h p
  host=$(db_conf "$1" "$2" host) || return 2
  port=$(db_conf "$1" "$2" port) || return 2
  if [ -z "$host" ] || [ -z "$port" ]; then
    # DATABASE_URL=postgres://<user>@<host>:<port>/<db>?<query>: drop the
    # query (it may hold an @), then the user part ends at the last @ (a
    # password may hold a /), and the host and port at the next /.
    url=$(grep -m1 -E '^DATABASE_URL=postgres(ql)?://' "$1/.env" | tr -d '\r')
    url=${url#*://}; url=${url%%[?#]*}
    hp=${url##*@}; hp=${hp%%/*}
    case $hp in
      \[*\]:*) h=${hp%%]*}; h=${h#[}; p=${hp##*]:} ;;   # [::1]:5432
      \[*\]) h=${hp#[}; h=${h%]}; p=5432 ;;
      *:*) h=${hp%%:*} p=${hp##*:} ;;
      *) h=$hp p=5432 ;;
    esac
    host=${host:-$h} port=${port:-$p}
  fi
  echo "$host|$port"
}

# db_psql <root> <database> <sql>: run SQL as the postgres superuser, in the
# profile's container or the default one (a project with no profile has no
# database.container, so "profile" gives the default there too).
db_psql() {
  docker exec "$(db_conf "$1" profile container)" psql -U postgres -d "$2" -v ON_ERROR_STOP=1 -qAtc "$3"
}

# db_url <root> <mode> <database>: a sed script that points the DATABASE_URL
# and MIGRATION_DATABASE_URL lines of a .env at <database>. hive also moves
# the host to its server (the localhost relay on that machine wedges) and
# drops the query; a profiled project keeps its own host and query unless its
# profile sets database.host or database.port.
db_url() {
  local hp=""
  if [ "$2" = hive ] || [ -n "$(db_conf "$1" "$2" host)$(db_conf "$1" "$2" port)" ]; then
    hp=$(db_server "$1" "$2") || return 2
    case ${hp%|*} in *:*) hp="[${hp%|*}]|${hp#*|}" ;; esac
    hp=${hp/|/:}
  fi
  if [ "$2" = hive ]; then
    echo "s#^(DATABASE_URL|MIGRATION_DATABASE_URL)=(postgres://[^@]*@)[^/]*/.*#\\1=\\2$hp/$3#"
  elif [ -n "$hp" ]; then
    echo "s#^(DATABASE_URL|MIGRATION_DATABASE_URL)=(postgres(ql)?://)([^@]*@)?[^/?]*/[^?]*#\\1=\\2\\4$hp/$3#"
  else
    echo "s#^(DATABASE_URL|MIGRATION_DATABASE_URL)=(postgres(ql)?://[^/]*)/[^?]*#\\1=\\2/$3#"
  fi
}

# db_clone <root> <mode> <template> <target>: make <target> a fresh copy of
# <template>; returns 1 when it cannot, for example while something is
# connected to the template, and leaves no half-made <target> behind.
db_clone() {
  local i sql
  db_psql "$1" postgres "DROP DATABASE IF EXISTS $4" > /dev/null 2>&1 || true
  for i in 1 2 3; do
    if db_psql "$1" postgres "CREATE DATABASE $4 TEMPLATE $3" > /dev/null 2>&1; then
      sql=$(db_conf "$1" "$2" clone_sql)
      if [ -n "$sql" ] && ! db_psql "$1" postgres "${sql//\{db\}/$4}" > /dev/null 2>&1; then
        db_drop "$1" "$4"
        return 1
      fi
      return 0
    fi
    [ "$i" = 3 ] || sleep "${BMAD_DB_RETRY_PAUSE:-2}"
  done
  return 1
}

# db_drop <root> <database>: drop it, closing any connection still open on it.
db_drop() {
  db_psql "$1" postgres "DROP DATABASE IF EXISTS $2 WITH (FORCE)" > /dev/null 2>&1 ||
    db_psql "$1" postgres "DROP DATABASE IF EXISTS $2" > /dev/null
}
