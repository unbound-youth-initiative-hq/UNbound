#!/usr/bin/env bash
set -euo pipefail
umask 077

if [[ $# -ne 2 || -z ${PGSERVICE:-} || ! -r ${PGSERVICEFILE:-} ]]; then
  printf 'Usage: PGSERVICE=profile PGSERVICEFILE=/path/to/services bash %s BACKUP_DIRECTORY RECIPIENTS_FILE\n' "$0" >&2
  exit 2
fi

destination=$1
recipients=$2
if [[ ! -d "$destination" || ! -w "$destination" || ! -s "$recipients" ]]; then
  printf 'Provide an existing writable backup directory and a nonempty age recipients file.\n' >&2
  exit 2
fi
for tool in pg_dump age; do
  if ! command -v "$tool" >/dev/null; then
    printf 'Required tool missing from PATH: %s\n' "$tool" >&2
    exit 2
  fi
done

timestamp=$(date -u '+%Y%m%dT%H%M%SZ')
partial=$(mktemp "$destination/.unbound-$timestamp.XXXXXXXX")
basename=${partial##*/}
archive="$destination/${basename#.}.dump.age"
trap 'rm -f -- "$partial"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Publish the archive only when both the snapshot and encryption succeed.
PGCONNECT_TIMEOUT=10 pg_dump --format=custom --schema=public --no-owner --no-privileges \
  --lock-wait-timeout=10s \
  | age --encrypt --recipients-file "$recipients" >"$partial"
mv -- "$partial" "$archive"
printf 'Backup created: %s\n' "$archive"
