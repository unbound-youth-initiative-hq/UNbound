#!/usr/bin/env bash
set -euo pipefail
umask 077

if [[ $# -ne 2 || ! -s ${1:-} || ! -s ${2:-} ]]; then
  printf 'Usage: bash %s ENCRYPTED_ARCHIVE AGE_PRIVATE_KEY\n' "$0" >&2
  exit 2
fi
for tool in age initdb pg_ctl pg_restore createdb psql; do
  if ! command -v "$tool" >/dev/null; then
    printf 'Required tool missing from PATH: %s\n' "$tool" >&2
    exit 2
  fi
done

# Every client below connects to the private Unix socket of a new local cluster.
unset PGSERVICE PGSERVICEFILE PGHOSTADDR PGOPTIONS PGPASSWORD PGPASSFILE
scratch=$(mktemp -d /tmp/unbound-restore.XXXXXXXX)
cleanup() {
  if [[ -f "$scratch/data/postmaster.pid" ]]; then
    pg_ctl -D "$scratch/data" -m immediate -w stop >/dev/null || return
  fi
  rm -rf -- "$scratch"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
username=unbound_restore
database=backup_rehearsal
local_connection=(--host="$scratch" --port=5432 --username="$username" --no-password)

initdb --pgdata="$scratch/data" --no-locale --encoding=UTF8 --auth=trust --username="$username" >/dev/null
pg_ctl -D "$scratch/data" -l "$scratch/postgres.log" \
  -o "-c listen_addresses='' -c unix_socket_directories='$scratch' -p 5432" -w start >/dev/null
createdb "${local_connection[@]}" --maintenance-db=postgres --template=template0 "$database"

age --decrypt --identity "$2" "$1" \
  | pg_restore "${local_connection[@]}" --dbname="$database" --clean --if-exists \
    --no-owner --no-privileges --single-transaction --exit-on-error

psql -X "${local_connection[@]}" --dbname="$database" --set=ON_ERROR_STOP=1 <<'SQL'
SELECT 'cohorts' AS record_type, count(*) FROM public.fellows_cohort
UNION ALL SELECT 'fellows', count(*) FROM public.fellows_fellow
UNION ALL SELECT 'Google accounts', count(*) FROM public.socialaccount_socialaccount WHERE provider = 'google'
UNION ALL SELECT 'invite codes', count(*) FROM public.fellows_invitecode
UNION ALL SELECT 'tasks', count(*) FROM public.fellows_task
UNION ALL SELECT 'WhenBound responses', count(*) FROM public.fellows_availabilitysubmission
UNION ALL SELECT 'earned badges', count(*) FROM public.fellows_fellowbadge WHERE earned
UNION ALL SELECT 'shared resources', count(*) FROM public.fellows_shareddriveresource;
SQL
printf 'Restore verified in a disposable local database.\n'
