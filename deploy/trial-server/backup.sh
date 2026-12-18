#!/bin/sh
# One checked copy of the trial database, and beside it, under the same name, the small
# files that belong to it (docs/trial-server.md, section 8). Usage: backup.sh TRIAL_DIR BACKUPS
# It holds the trial's lock, so the two are from one moment: it waits for a run to end.
# State archives whose database copy has been rotated away go too.
set -eu
trial=$1 dest=$2 db=finaethrex-trial-10000.db
app=$(cd "$(dirname "$0")/../.." && pwd)
umask 077
exec 9>>"$trial/$db.trial-lock"
flock -w "${LOCK_WAIT:-9000}" 9 || { echo "a trial run is still in progress: no backup" >&2; exit 1; }
line=$("${PYTHON:-$app/.venv/bin/python}" -m finaethrex.store.backup --db "$trial/$db" --dest "$dest")
echo "$line"
# The copy just made, by its own line ("backup ok: PATH size=..."): not the last by name.
copy=${line#backup ok: }
copy=${copy%% size=*}
[ -f "$copy" ] || { echo "cannot tell which copy was made" >&2; exit 1; }
( cd "$trial" && find . -maxdepth 1 -type f -name "$db.trial*" ! -name '*.trial-lock' \
    ! -name '*.tmp' -print0 | tar --null -czf "$copy.state.tgz.tmp" -T - )
mv "$copy.state.tgz.tmp" "$copy.state.tgz"
for s in "$dest"/*.db.state.tgz; do
  [ -e "${s%.state.tgz}" ] || rm -- "$s"
done
echo "state ok: $copy.state.tgz"
