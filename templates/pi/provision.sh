#!/bin/bash
# Batocera Raspberry Pi 5 provisioner: Pi-side applier.
#
#   provision.sh --apply    [--source DIR] [--ssh-mode|--first-boot]
#   provision.sh --dry-run  [--source DIR] [--ssh-mode]      show every change, write nothing
#   provision.sh --final-ssh [--source DIR]                   keep / change root password / disable SSH
#   provision.sh --late                                       steps that need running services (Syncthing)
#   provision.sh --rollback <timestamp>                       restore a backup taken by --apply
#
# Idempotent: running --apply twice makes no further changes.
# Log: /userdata/system/logs/provision.log   Backups: /userdata/system/provision/backups/<timestamp>/

set -u

ACTION=""
SRC="$(cd "$(dirname "$0")" && pwd)"
MODE="ssh"
ROLLBACK_TS=""
FORCE=0
while [ $# -gt 0 ]; do
    case "$1" in
        --apply) ACTION=apply ;;
        --dry-run) ACTION=dry ;;
        --final-ssh) ACTION=final ;;
        --late) ACTION=late ;;
        --rollback) ACTION=rollback; ROLLBACK_TS="${2:-}"; shift ;;
        --source) SRC="$2"; shift ;;
        --ssh-mode) MODE=ssh ;;
        --first-boot) MODE=firstboot ;;
        --force) FORCE=1 ;;
        -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
    shift
done
[ -n "$ACTION" ] || { sed -n '2,12p' "$0"; exit 2; }

# shellcheck source=lib.sh
. "$SRC/lib.sh" || { echo "cannot load $SRC/lib.sh" >&2; exit 1; }
[ "$ACTION" = dry ] && DRY_RUN=1
F="$SRC/files"
ES_STOPPED=0
RC_OK=0

on_exit() {
    boot_ro
    if [ "$ES_STOPPED" = 1 ] && [ "$RC_OK" != 1 ] && [ -z "$ROOT" ]; then
        # failure after stopping EmulationStation: bring it back so the TV is not left blank
        (nohup /etc/init.d/S31emulationstation start >/dev/null 2>&1 &)
    fi
    cleanup_tmp
}
trap on_exit EXIT

if [ "$ACTION" != rollback ]; then
    # shellcheck source=/dev/null
    . "$SRC/provision.env" || die init "cannot read provision.env"
    if [ -f "$F/secrets.env" ]; then
        # shellcheck source=/dev/null
        . "$F/secrets.env"
    fi
fi

# =============================================================== steps
preflight() {
    local ver major model
    [ -d "$USERDATA/system" ] || die preflight "$USERDATA/system not found: is /userdata mounted?"
    ver="$(cat "$ROOT/usr/share/batocera/batocera.version" 2>/dev/null || true)"
    major="${ver%%[!0-9]*}"
    if [ -z "$major" ]; then
        warn preflight "cannot read the Batocera version"
    elif [ "$major" -lt 44 ]; then
        warn preflight "Batocera $major found; this tool targets v44 or newer"
    else
        ok preflight "Batocera $ver"
    fi
    model="$(tr -d '\0' <"$ROOT/proc/device-tree/model" 2>/dev/null || true)"
    case "$model" in
        *"Raspberry Pi 5"*) ok preflight "$model" ;;
        *) warn preflight "board is '${model:-unknown}', not a Raspberry Pi 5; continuing" ;;
    esac
    if [ "$DRY_RUN" != 1 ] && [ "$FORCE" != 1 ] && [ -f "$PROV_HOME/state" ] && \
       [ "$(cut -d' ' -f1 "$PROV_HOME/state")" = "$PROV_PROFILE_HASH" ] && [ "$MODE" = firstboot ]; then
        ok preflight "profile $PROV_PROFILE_HASH already applied; nothing to do"
        RC_OK=1
        exit 0
    fi
}

stage_bundle() {
    [ "$DRY_RUN" = 1 ] && return 0
    [ "$SRC" = "$PROV_HOME/bundle" ] && return 0
    mkdir -p "$PROV_HOME/bundle" || die stage "cannot create $PROV_HOME/bundle"
    cp -a "$SRC/." "$PROV_HOME/bundle/" || die stage "cannot copy bundle"
    rm -f "$PROV_HOME/bundle/files/secrets.env"
    chmod 700 "$PROV_HOME"
    ok stage "bundle copied to ${PROV_HOME#"$ROOT"}/bundle"
}

stop_es() {
    [ "$MODE" = ssh ] && [ "$DRY_RUN" != 1 ] && [ -z "$ROOT" ] || return 0
    if pidof emulationstation >/dev/null 2>&1; then
        /etc/init.d/S31emulationstation stop >/dev/null 2>&1 || true
        ES_STOPPED=1
        ok es "EmulationStation stopped so it cannot overwrite settings"
    fi
}

step_boot() {
    local t
    # config.txt: managed fan block
    if [ -f "$BOOT/config.txt" ]; then
        t="$TMPD/config.txt"
        awk -v s="# >>> provisioner (managed block, do not edit by hand)" -v e="# <<< provisioner" '
            $0 == s { skip = 1; next } skip && $0 == e { skip = 0; next } !skip { print }' "$BOOT/config.txt" \
            | awk '{ lines[NR] = $0 } END { n = NR; while (n > 0 && lines[n] ~ /^[ \t]*$/) n--; for (i = 1; i <= n; i++) print lines[i] }' >"$t"
        if grep -q '[^[:space:]]' "$F/config.block"; then
            { echo; echo "# >>> provisioner (managed block, do not edit by hand)"; cat "$F/config.block"; echo "# <<< provisioner"; } >>"$t"
        fi
        install_file boot "$t" "$BOOT/config.txt" -
    else
        warn boot "/boot/config.txt not found; skipping fan curve"
    fi
    # cmdline.txt: one line; replace our video= argument
    if [ -f "$BOOT/cmdline.txt" ]; then
        t="$TMPD/cmdline.txt"
        head -n1 "$BOOT/cmdline.txt" | tr ' ' '\n' | grep -v '^video=HDMI-A-1:' | grep -v '^$' >"$t.words" || true
        [ -n "$PROV_CMDLINE_VIDEO" ] && echo "$PROV_CMDLINE_VIDEO" >>"$t.words"
        tr '\n' ' ' <"$t.words" | sed 's/ $//' >"$t"; echo >>"$t"
        install_file boot "$t" "$BOOT/cmdline.txt" -
    fi
    # batocera-boot.conf
    if [ -f "$BOOT/batocera-boot.conf" ]; then
        t="$TMPD/batocera-boot.conf"
        cp "$BOOT/batocera-boot.conf" "$t"
        while IFS= read -r line || [ -n "$line" ]; do
            [ -n "$line" ] || continue
            # es.resolution is decided by step_video
            [ "${line%%=*}" = es.resolution ] && [ "$PROV_VIDEO_LOCK" = 1 ] && continue
            kv_set "$t" "${line%%=*}" "${line#*=}"
        done <"$F/bootconf.set"
        install_file boot "$t" "$BOOT/batocera-boot.conf" -
    else
        warn boot "/boot/batocera-boot.conf not found"
    fi
}

list_modes() {
    [ -z "$ROOT" ] || return 1
    (
        # shellcheck source=/dev/null
        . /etc/profile.d/xdg.sh 2>/dev/null; . /etc/profile.d/wayland.sh 2>/dev/null
        batocera-resolution listModes 2>/dev/null
    )
}

step_video() {
    local mode t
    [ "$PROV_VIDEO_LOCK" = 1 ] || { skip video "1080p60 lock not requested"; return 0; }
    mode="$PROV_VIDEO_FALLBACK"
    if [ "$MODE" = ssh ] && list_modes | grep -q "^${PROV_VIDEO_EXACT}:"; then
        mode="$PROV_VIDEO_EXACT"
        ok video "TV offers $PROV_VIDEO_EXACT; locking it"
    elif [ "$MODE" = ssh ]; then
        warn video "$PROV_VIDEO_EXACT not in 'batocera-resolution listModes'; using $PROV_VIDEO_FALLBACK"
    else
        log INFO video "first boot: using $PROV_VIDEO_FALLBACK; the SSH step locks 60 Hz once the TV's modes can be read"
    fi
    set_conf video global.videomode "$mode"
    if [ -f "$BOOT/batocera-boot.conf" ]; then
        t="$TMPD/bootconf.video"
        cp "$BOOT/batocera-boot.conf" "$t"
        kv_set "$t" es.resolution "$mode"
        install_file video "$t" "$BOOT/batocera-boot.conf" -
    fi
}

step_conf() {
    local line esc
    while IFS= read -r line || [ -n "$line" ]; do
        [ -n "$line" ] || continue
        set_conf conf "${line%%=*}" "${line#*=}"
    done <"$F/conf.set"
    if [ "$PROV_WIFI" = 1 ] && [ -n "${PROV_WIFI_KEY:-}" ]; then
        set_conf wifi wifi.key "$PROV_WIFI_KEY"
    fi
    if [ "$PROV_RETROACHIEVEMENTS" = 1 ] && [ -n "${PROV_CHEEVOS_PASSWORD:-}" ]; then
        # batocera.conf needs # ; $ escaped with a backslash
        esc="$(printf '%s' "$PROV_CHEEVOS_PASSWORD" | sed 's/[#;$]/\\&/g')"
        set_conf retroachievements global.retroachievements.password "$esc"
    fi
}

step_hidden() {
    local cur merged w t
    [ -n "$PROV_HIDDEN_SYSTEMS" ] || { skip hide "no systems to hide"; return 0; }
    t="$TMPD/es_settings.cfg"
    if [ -f "$ES_SETTINGS" ]; then
        cp "$ES_SETTINGS" "$t"
    else
        printf '<?xml version="1.0"?>\n<config>\n</config>\n' >"$t"
    fi
    cur="$(sed -n 's/.*name="HiddenSystems" value="\([^"]*\)".*/\1/p' "$t" | head -n1)"
    merged="$cur"
    for w in $PROV_HIDDEN_SYSTEMS; do
        case ";$merged;" in *";$w;"*) ;; *) merged="${merged:+$merged;}$w" ;; esac
    done
    if grep -q 'name="HiddenSystems"' "$t"; then
        V="$merged" awk '/name="HiddenSystems"/ { match($0, /^[ \t]*/); printf "%s<string name=\"HiddenSystems\" value=\"%s\" />\n", substr($0, 1, RLENGTH), ENVIRON["V"]; next } { print }' "$t" >"$t.new"
    else
        V="$merged" awk '/<\/config>/ && !d { printf "\t<string name=\"HiddenSystems\" value=\"%s\" />\n", ENVIRON["V"]; d = 1 } { print }' "$t" >"$t.new"
    fi
    install_file hide "$t.new" "$ES_SETTINGS" 644
}

step_services() {
    local s cur want=""
    for s in $PROV_SERVICES; do
        if [ -f "$F/services/$s" ]; then
            install_file services "$F/services/$s" "$USERDATA/system/services/$s" 755
        fi
    done
    # system.services: keep what the user enabled, add ours, drop our managed ones no longer wanted
    cur="$(conf_get system.services)"
    for s in $cur; do
        case "$s" in
            tailscale_svc|netmount_svc|provisioner_once)
                case " $PROV_SERVICES " in *" $s "*) ;; *) continue ;; esac ;;
        esac
        case " $want " in *" $s "*) ;; *) want="$want $s" ;; esac
    done
    for s in $PROV_SERVICES; do
        case " $want " in *" $s "*) ;; *) want="$want $s" ;; esac
    done
    want="$(echo "$want" | xargs)"
    if [ -n "$want" ] || [ -n "$cur" ]; then
        set_conf services system.services "$want"
    fi
}

step_tailscale() {
    local t
    [ "$PROV_TAILSCALE" = 1 ] || return 0
    [ "$DRY_RUN" = 1 ] || mkdir -p -m 700 "$USERDATA/system/tailscale"
    if [ -n "${PROV_TAILSCALE_AUTHKEY:-}" ]; then
        t="$TMPD/authkey"
        printf '%s\n' "$PROV_TAILSCALE_AUTHKEY" >"$t"
        install_file tailscale "$t" "$USERDATA/system/tailscale/authkey" 600 secret
    else
        log INFO tailscale "no auth key: the login URL will be in /userdata/system/logs/tailscale.log after boot"
    fi
}

step_mounts() {
    local i=0 kind remote mp opts cred u p t
    [ -f "$F/mounts.conf" ] || return 0
    install_file mounts "$F/mounts.conf" "$PROV_HOME/mounts.conf" 644
    while IFS='|' read -r kind remote mp _opts cred || [ -n "$kind" ]; do
        case "$kind" in smb|nfs) ;; *) continue ;; esac
        i=$((i + 1))
        [ "$DRY_RUN" = 1 ] || mkdir -p "$ROOT$mp"
        if [ "$kind" = smb ] && [ -n "$cred" ]; then
            eval "u=\${PROV_SMB_USER_$i:-guest}"
            eval "p=\${PROV_SMB_PASS_$i:-}"
            if [ -z "${p}" ] && [ -f "$ROOT$cred" ] && [ ! -f "$F/secrets.env" ]; then
                skip mounts "keeping existing credentials for $remote"
                continue
            fi
            t="$TMPD/smb$i.cred"
            printf 'username=%s\npassword=%s\n' "$u" "$p" >"$t"
            install_file mounts "$t" "$ROOT$cred" 600 secret
        fi
    done <"$F/mounts.conf"
}

step_syncthing() {
    [ "$PROV_SYNCTHING" = 1 ] || return 0
    [ "$DRY_RUN" = 1 ] || mkdir -p "$USERDATA/system/configs/syncthing" "$USERDATA/saves"
    install_file syncthing "$F/stignore" "$USERDATA/saves/.stignore" 644
    log INFO syncthing "web UI: http://${PROV_HOSTNAME}.local:8384 (with Enforce Security on: ssh -L 8384:127.0.0.1:8384 root@${PROV_HOSTNAME}.local)"
}

step_moonlight() {
    local gl="$USERDATA/roms/ports/gamelist.xml" t
    [ "$PROV_MOONLIGHT" = 1 ] || return 0
    [ "$DRY_RUN" = 1 ] || mkdir -p "$USERDATA/roms/moonlight"
    case "$PROV_MOONLIGHT_MODE" in
        ports|both)
            install_file moonlight "$F/moonlight/Moonlight.sh" "$USERDATA/roms/ports/Moonlight.sh" 755
            t="$TMPD/gamelist.xml"
            if [ -f "$gl" ] && grep -q '<path>./Moonlight.sh</path>' "$gl"; then
                skip moonlight "ports gamelist already lists Moonlight.sh"
            else
                if [ -f "$gl" ] && grep -q '</gameList>' "$gl"; then
                    awk -v f="$F/moonlight/gamelist_entry.xml" '/<\/gameList>/ && !d { while ((getline l < f) > 0) print l; d = 1 } { print }' "$gl" >"$t"
                else
                    { echo '<?xml version="1.0"?>'; echo '<gameList>'; cat "$F/moonlight/gamelist_entry.xml"; echo '</gameList>'; } >"$t"
                fi
                install_file moonlight "$t" "$gl" 644
            fi
            ;;
    esac
    if [ "$PROV_MOONLIGHT_AUTOSTART" = 1 ]; then
        install_file moonlight "$F/moonlight/Moonlight.sh" "$PROV_HOME/moonlight_autostart.sh" 755
    fi
    if [ "$MODE" = firstboot ]; then
        log INFO moonlight "pair later with: python provision_batocera.py apply-ssh (or: batocera-moonlight pair $PROV_MOONLIGHT_HOST)"
    fi
}

step_sshkey() {
    local ak="$USERDATA/system/.ssh/authorized_keys" t
    [ "$PROV_SSH_KEY" = 1 ] && [ -f "$F/authorized_key.pub" ] || return 0
    if [ -f "$ak" ] && grep -qxF "$(cat "$F/authorized_key.pub")" "$ak"; then
        skip sshkey "key already authorised"
        return 0
    fi
    t="$TMPD/authorized_keys"
    { [ -f "$ak" ] && cat "$ak"; cat "$F/authorized_key.pub"; } >"$t"
    [ "$DRY_RUN" = 1 ] || mkdir -p -m 700 "$USERDATA/system/.ssh"
    install_file sshkey "$t" "$ak" 600
}

finalize() {
    if [ "$DRY_RUN" = 1 ]; then
        log INFO summary "dry run: $CHANGES change(s) would be made; nothing was written"
        return 0
    fi
    mkdir -p "$PROV_HOME"
    echo "$PROV_PROFILE_HASH $TS $PROV_TOOL_VERSION" >"$PROV_HOME/state"
    if [ "$MODE" = firstboot ] && [ -f "$BOOT/network-connman.config" ] && [ "$PROV_WIFI" = 1 ]; then
        # Wi-Fi now lives in batocera.conf; remove the plaintext passphrase from the FAT32 partition
        boot_rw
        rm -f "$BOOT/network-connman.config" && ok wifi "removed /boot/network-connman.config (Wi-Fi is in batocera.conf now)"
    fi
    if [ "$CHANGES" -gt 0 ]; then
        ok summary "$CHANGES change(s) applied; backups in ${BACKUP_DIR#"$ROOT"} (undo: provision.sh --rollback $TS)"
    else
        ok summary "0 change(s) applied; everything already matched the profile"
    fi
}

scrub_secrets() {
    [ "$DRY_RUN" = 1 ] && return 0
    rm -f "$F/secrets.env" "$PROV_HOME/bundle/files/secrets.env"
}

final_ssh() {
    case "$PROV_FINAL_SSH" in
        keep)
            ok ssh "SSH stays on (login root / linux)"
            ;;
        password)
            [ -n "${PROV_ROOT_PASSWORD:-}" ] || die ssh "no new root password supplied"
            set_conf ssh system.security.enabled 1
            if [ "$DRY_RUN" = 1 ]; then
                log DIFF ssh "would set a new root password (batocera-config setRootPassword)"
            elif [ -z "$ROOT" ]; then
                boot_rw
                batocera-config setRootPassword "$PROV_ROOT_PASSWORD" || die ssh "batocera-config setRootPassword failed"
                ok ssh "root password changed; Enforce Security is on (applies after reboot)"
            else
                ok ssh "test root: would run batocera-config setRootPassword"
            fi
            ;;
        disable)
            set_conf ssh system.ssh.enabled 0
            warn ssh "SSH turns off after reboot. To turn it back on: remove system.ssh.enabled=0 from batocera.conf (keyboard + F1 file manager, or re-flash)"
            ;;
    esac
}

late() {
    local home="$USERDATA/system/configs/syncthing" n=0 st myid
    st="syncthing cli --home=$home"
    if [ "$PROV_SYNCTHING" = 1 ] && [ -n "$PROV_SYNCTHING_DEVICE_ID" ]; then
        until $st show system >/dev/null 2>&1; do
            n=$((n + 1))
            [ "$n" -ge 60 ] && { warn late "Syncthing API not reachable after 5 minutes; add the PC from its web UI instead"; break; }
            sleep 5
        done
        if [ "$n" -lt 60 ]; then
            if $st config devices list 2>/dev/null | grep -qx "$PROV_SYNCTHING_DEVICE_ID"; then
                skip late "Syncthing device already known"
            else
                $st config devices add --device-id "$PROV_SYNCTHING_DEVICE_ID" --name "$PROV_SYNCTHING_DEVICE_NAME" \
                    && ok late "added Syncthing device $PROV_SYNCTHING_DEVICE_NAME" || warn late "could not add the Syncthing device"
            fi
            if ! $st config folders list 2>/dev/null | grep -qx "batocera-saves"; then
                $st config folders add --id batocera-saves --label "Batocera saves" --path /userdata/saves \
                    && ok late "shared /userdata/saves as folder batocera-saves" || warn late "could not add the saves folder"
            fi
            $st config folders batocera-saves devices add --device-id "$PROV_SYNCTHING_DEVICE_ID" >/dev/null 2>&1 || true
            myid="$($st show system 2>/dev/null | sed -n 's/.*"myID": *"\([^"]*\)".*/\1/p')"
            [ -n "$myid" ] && log INFO late "this Pi's Syncthing device ID: $myid (accept it on your PC)"
        fi
    fi
    conf_list_remove late system.services provisioner_once
}

rollback() {
    local dir="$PROV_HOME/backups/$ROLLBACK_TS" kind rel state
    [ -n "$ROLLBACK_TS" ] && [ -f "$dir/MANIFEST" ] || die rollback "no backup '$ROLLBACK_TS' (see $PROV_HOME/backups)"
    if [ -z "$ROOT" ] && pidof emulationstation >/dev/null 2>&1; then
        /etc/init.d/S31emulationstation stop >/dev/null 2>&1 || true
    fi
    # newest change first
    awk '{ l[NR] = $0 } END { for (i = NR; i > 0; i--) print l[i] }' "$dir/MANIFEST" | while IFS='|' read -r kind rel state; do
        [ "$kind" = file ] || continue
        under_boot "$ROOT$rel" && boot_rw
        if [ "$state" = existed ]; then
            if cp "$dir/files$rel" "$ROOT$rel"; then ok rollback "restored $rel"; else fail rollback "could not restore $rel"; fi
        else
            rm -f "$ROOT$rel" && ok rollback "removed $rel"
        fi
    done
    boot_ro
    ok rollback "backup $ROLLBACK_TS restored; reboot to finish"
}

# =============================================================== main
case "$ACTION" in
    apply|dry)
        log INFO start "provisioner $PROV_TOOL_VERSION, profile $PROV_PROFILE_HASH, mode $MODE$( [ "$DRY_RUN" = 1 ] && echo ', DRY RUN')"
        preflight
        stage_bundle
        stop_es
        step_boot
        step_video
        step_conf
        step_hidden
        step_services
        step_tailscale
        step_mounts
        step_syncthing
        step_moonlight
        step_sshkey
        if [ "$MODE" = firstboot ] && [ "${PROV_FINAL_SSH_AT_FIRST_BOOT:-0}" = 1 ]; then
            final_ssh
        fi
        finalize
        # in SSH mode the host still needs secrets.env for --final-ssh; it deletes the folder after
        [ "$MODE" = firstboot ] && scrub_secrets
        ;;
    final)
        final_ssh
        scrub_secrets
        ;;
    late)
        late
        ;;
    rollback)
        rollback
        ;;
esac
RC_OK=1
exit 0
