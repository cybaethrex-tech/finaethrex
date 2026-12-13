#!/bin/sh
# Put a backup of the trial back (docs/trial-server.md, section 8), as the trial's user.
# Usage: restore.sh TRIAL_DIR COPY.db
# Refused while a run is in progress, or on a closed trial. The replacement is made whole
# in a folder of its own first; only then is what was there set aside, never deleted.
# Paid runs made after the copy are not in it, so the budget would not count them: the
# restored trial is always left stopped (free updates only) until the owner has checked.
set -eu
db=finaethrex-trial-10000.db
umask 077
refuse() { echo "$1: nothing changed" >&2; exit 1; }
trial=$(cd "$1" && pwd) || refuse "no folder $1"
copy=$(readlink -f -- "$2") || refuse "no $2"
[ -f "$copy" ] && [ -f "$copy.state.tgz" ] || refuse "no $copy with its .state.tgz"
[ -f "$trial/$db" ] || refuse "no trial database in $trial"
exec 9>>"$trial/$db.trial-lock"
flock -n 9 || refuse "a trial run is in progress"
[ ! -e "$trial/$db.trial-closed" ] || refuse "the trial is closed, and a closed trial stays closed"

stamp=$(date -u +%Y%m%dT%H%M%SZ)
new=$(mktemp -d "$trial/../restoring-$stamp-XXXX")
trap 'rm -rf -- "$new"' EXIT
tar -xzf "$copy.state.tgz" -C "$new" || refuse "cannot unpack $copy.state.tgz"
[ -f "$new/$db.trial.json" ] || refuse "no marker in the state archive"
if [ -f "$trial/$db.trial-stopped" ]; then
  cp -- "$trial/$db.trial-stopped" "$new/$db.trial-stopped"
elif [ ! -f "$new/$db.trial-stopped" ]; then
  printf '{"stopped_at": "%s", "reasons": ["restored from a backup: the owner must check the paid runs made since it"]}\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%S+00:00)" > "$new/$db.trial-stopped"
fi
cp -- "$copy" "$new/$db" || refuse "cannot copy $copy"
cmp -s -- "$copy" "$new/$db" || refuse "the new copy differs from $copy"

aside=$(mktemp -d "$trial/../set-aside-$stamp-XXXX")
echo "setting aside what is there in $aside"
for f in "$trial/$db"*; do
  case $f in *.trial-lock) ;; *) mv -- "$f" "$aside"/ ;; esac
done
# The database last: cut short before it, there is no trial to run, never one not stopped.
mv -- "$new/$db.trial-stopped" "$trial"/
for f in "$new/$db".trial*; do mv -- "$f" "$trial"/; done
mv -- "$new/$db" "$trial"/
echo "restored $copy; no paid run until the stop file is removed"
