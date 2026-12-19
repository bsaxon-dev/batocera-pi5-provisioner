#!/bin/bash
# provisioner-first-boot-hook
# Batocera runs /boot/postshare.sh with "start" on every boot, right after
# /userdata is mounted and before EmulationStation starts. This hook runs the
# provisioner bundle in /boot/provision once, then renames itself to
# postshare.sh.done. After 3 failed boots it gives up so the Pi still boots.

[ "$1" = "start" ] || exit 0

BUNDLE=/boot/provision
LOG=/userdata/system/logs/provision.log
TRIES=/userdata/system/provision/firstboot-attempts

[ -f "$BUNDLE/provision.sh" ] || exit 0
mkdir -p /userdata/system/logs /userdata/system/provision

n=$(( $(cat "$TRIES" 2>/dev/null || echo 0) + 1 ))
echo "$n" >"$TRIES"

echo "$(date '+%Y-%m-%d %H:%M:%S') INFO hook: first-boot provisioning, attempt $n" >>"$LOG"
bash "$BUNDLE/provision.sh" --apply --first-boot --source "$BUNDLE" >>"$LOG" 2>&1
rc=$?

if [ "$rc" -eq 0 ] || [ "$n" -ge 3 ]; then
    if mount -o remount,rw /boot; then
        # Secrets must not stay on the FAT32 partition.
        rm -f "$BUNDLE/files/secrets.env"
        mv -f /boot/postshare.sh /boot/postshare.sh.done
        sync
        mount -o remount,ro /boot
    fi
    if [ "$rc" -eq 0 ]; then
        echo "$(date '+%Y-%m-%d %H:%M:%S') OK hook: done; hook renamed to postshare.sh.done" >>"$LOG"
    else
        echo "$(date '+%Y-%m-%d %H:%M:%S') FAIL hook: gave up after $n attempts; run the SSH step to finish" >>"$LOG"
    fi
fi
exit 0
