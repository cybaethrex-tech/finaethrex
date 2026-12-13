#!/bin/sh
# Put a backup of the trial back (docs/trial-server.md, section 8), as the trial's user.
# Usage: restore.sh TRIAL_DIR COPY.db
# Refused while a run is in progress. What was there is set aside whole, never deleted.
# Paid runs made after the copy are not in it, so the budget would not count them: the
# restored trial is always left stopped (free updates only) until the owner has checked.
set -eu
trial=$1 copy=$2 db=finaethrex-trial-10000.db
umask 077
[ -f "$copy" ] && [ -f "$copy.state.tgz" ] || { echo "no $copy with its .state.tgz: nothing changed" >&2; exit 1; }
tar -tzf "$copy.state.tgz" | grep -qxF "./$db.trial.json" || { echo "no marker in the state archive: nothing changed" >&2; exit 1; }
cd "$trial"
exec 9>>"$db.trial-lock"
flock -n 9 || { echo "a trial run is in progress: nothing changed" >&2; exit 1; }
aside=$(mktemp -d "../set-aside-$(date -u +%Y%m%dT%H%M%SZ)-XXXX")
for f in "$db"*; do
  case $f in *.trial-lock) ;; *) mv -- "$f" "$aside"/ ;; esac
done
cp -- "$copy" "$db"
tar -xzf "$copy.state.tgz"
if [ -f "$aside/$db.trial-stopped" ]; then
  cp -- "$aside/$db.trial-stopped" "$db.trial-stopped"
elif [ ! -f "$db.trial-stopped" ]; then
  printf '{"stopped_at": "%s", "reasons": ["restored from a backup: the owner must check the paid runs made since it"]}\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%S+00:00)" > "$db.trial-stopped"
fi
echo "restored $copy; what was there is in $trial/$aside; no paid run until the stop file is removed"
