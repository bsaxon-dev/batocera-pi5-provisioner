# shellcheck shell=bash
# Helpers for provision.sh: paths, logging, backups, idempotent file and key edits.
# PROV_ROOT is empty on the Pi; tests set it to a fake root directory.

ROOT="${PROV_ROOT:-}"
USERDATA="$ROOT/userdata"
BOOT="$ROOT/boot"
PROV_HOME="$USERDATA/system/provision"
LOGFILE="$USERDATA/system/logs/provision.log"
CONF="$USERDATA/system/batocera.conf"
ES_SETTINGS="$USERDATA/system/configs/emulationstation/es_settings.cfg"
TS="${PROV_TS:-$(date +%Y%m%d-%H%M%S)}"
BACKUP_DIR="$PROV_HOME/backups/$TS"
BOOTCONF_MARKER="### Below are copied values"

DRY_RUN=0
CHANGES=0
BOOT_RW=0
BACKED_UP=" "
TMPD="$(mktemp -d "${TMPDIR:-/tmp}/provision.XXXXXX")"

# ---------------------------------------------------------------- logging
log() {
    local lvl="$1" step="$2"; shift 2
    local line
    line="$(date '+%Y-%m-%d %H:%M:%S') $lvl $step: $*"
    echo "$line"
    if [ "$DRY_RUN" != 1 ]; then
        mkdir -p "$(dirname "$LOGFILE")" 2>/dev/null && echo "$line" >>"$LOGFILE"
    fi
}
ok()   { log OK "$@"; }
skip() { log SKIP "$@"; }
warn() { log WARN "$@"; }
fail() { log FAIL "$@"; }
die()  {
    fail "$@"
    if [ "$DRY_RUN" != 1 ] && [ -s "$BACKUP_DIR/MANIFEST" ]; then
        log INFO rollback "undo this run with: bash $PROV_HOME/bundle/provision.sh --rollback $TS"
    fi
    exit 1
}

is_secret_key() {
    case "$1" in
        *password*|*.key|*authkey*|*psk*) return 0 ;;
    esac
    return 1
}

# ---------------------------------------------------------------- /boot (FAT32, read-only at runtime)
under_boot() { case "$1" in "$BOOT"/*) return 0 ;; esac; return 1; }

boot_rw() {
    [ -n "$ROOT" ] && return 0
    [ "$BOOT_RW" = 1 ] && return 0
    mount -o remount,rw /boot || die boot "cannot remount /boot read-write"
    BOOT_RW=1
}

boot_ro() {
    [ "$BOOT_RW" = 1 ] || return 0
    sync
    mount -o remount,ro /boot || warn boot "could not remount /boot read-only; it will be read-only after reboot"
    BOOT_RW=0
}

# ---------------------------------------------------------------- backups
# MANIFEST lines: file|<path without PROV_ROOT>|existed  or  file|<path>|new
backup_file() {
    local path="$1" rel="${1#"$ROOT"}"
    [ "$DRY_RUN" = 1 ] && return 0
    case "$BACKED_UP" in *" $path "*) return 0 ;; esac
    BACKED_UP="$BACKED_UP$path "
    mkdir -p "$BACKUP_DIR/files$(dirname "$rel")" || die backup "cannot create $BACKUP_DIR"
    if [ -e "$path" ]; then
        if under_boot "$path"; then
            boot_rw   # FAT32: no owners or modes to preserve
            cp "$path" "$path.bak.$TS" || die backup "cannot back up $rel"
            cp "$path" "$BACKUP_DIR/files$rel" || die backup "cannot back up $rel"
        else
            cp -p "$path" "$path.bak.$TS" || die backup "cannot back up $rel"
            cp -p "$path" "$BACKUP_DIR/files$rel" || die backup "cannot back up $rel"
        fi
        echo "file|$rel|existed" >>"$BACKUP_DIR/MANIFEST"
    else
        echo "file|$rel|new" >>"$BACKUP_DIR/MANIFEST"
    fi
}

# ---------------------------------------------------------------- files
# install_file <step> <new content file> <target> <mode|-> [secret]   (- = leave mode alone, for FAT32)
# Writes only when the content differs. Dry-run prints a unified diff instead.
install_file() {
    local step="$1" src="$2" dest="$3" mode="$4" secret="${5:-}" rel="${3#"$ROOT"}"
    if [ -e "$dest" ] && cmp -s "$src" "$dest"; then
        skip "$step" "$rel already up to date"
        return 0
    fi
    CHANGES=$((CHANGES + 1))
    if [ "$DRY_RUN" = 1 ]; then
        if [ -n "$secret" ]; then
            log DIFF "$step" "$rel would be $( [ -e "$dest" ] && echo changed || echo created ) (holds secrets, content hidden)"
        elif [ -e "$dest" ]; then
            log DIFF "$step" "$rel would change:"
            diff -u "$dest" "$src" | sed '1,2d' || true
        else
            log DIFF "$step" "$rel would be created:"
            sed 's/^/+/' "$src"
        fi
        return 0
    fi
    backup_file "$dest"
    under_boot "$dest" && boot_rw
    mkdir -p "$(dirname "$dest")" || die "$step" "cannot create $(dirname "$rel")"
    cp "$src" "$dest.tmp.$$" || die "$step" "cannot write $rel"
    if [ "$mode" != - ]; then chmod "$mode" "$dest.tmp.$$" || die "$step" "cannot chmod $rel"; fi
    mv -f "$dest.tmp.$$" "$dest" || die "$step" "cannot write $rel"
    ok "$step" "wrote $rel"
}

# ---------------------------------------------------------------- key=value files
kv_get() { # kv_get <file> <key>
    [ -f "$1" ] || return 0
    K="$2" awk 'BEGIN{k=ENVIRON["K"]"="}
        { l=$0; sub(/^[ \t]+/, "", l); if (index(l, k) == 1) { print substr(l, length(k) + 1); exit } }' "$1"
}

kv_set() { # kv_set <file> <key> <value>   (in place; same rules as render/boot.py set_key)
    local file="$1" mode=append
    [ -f "$file" ] || : >"$file"
    if K="$2" awk 'BEGIN{k=ENVIRON["K"]"="; f=1} { l=$0; sub(/^[ \t]+/, "", l); if (index(l, k) == 1) f=0 } END{exit f}' "$file"; then
        mode=active
    elif K="$2" awk 'BEGIN{k=ENVIRON["K"]"="; f=1} { l=$0; sub(/^[ \t]*#[ \t]*/, "", l); if ($0 ~ /^[ \t]*#/ && index(l, k) == 1) f=0 } END{exit f}' "$file"; then
        mode=commented
    elif grep -qF "$BOOTCONF_MARKER" "$file"; then
        mode=marker
    fi
    K="$2" V="$3" M="$BOOTCONF_MARKER" MODE="$mode" awk '
        BEGIN { k = ENVIRON["K"] "="; line = ENVIRON["K"] "=" ENVIRON["V"]; mode = ENVIRON["MODE"]; done = 0 }
        {
            l = $0; sub(/^[ \t]+/, "", l)
            c = $0; sub(/^[ \t]*#[ \t]*/, "", c)
            if (mode == "active" && index(l, k) == 1) { if (!done) { print line; done = 1 }; next }
            if (mode == "commented" && !done && $0 ~ /^[ \t]*#/ && index(c, k) == 1) { print line; done = 1; next }
            if (mode == "marker" && !done && index($0, ENVIRON["M"]) == 1) { print line; done = 1 }
            print
        }
        END { if (!done) print line }' "$file" >"$file.kv.$$" && mv -f "$file.kv.$$" "$file"
}

# ---------------------------------------------------------------- batocera.conf
conf_get() {
    if [ -z "$ROOT" ] && command -v batocera-settings-get >/dev/null 2>&1; then
        batocera-settings-get "$1" 2>/dev/null || true
    else
        kv_get "$CONF" "$1"
    fi
}

# set_conf <step> <key> <value>
set_conf() {
    local step="$1" key="$2" val="$3" cur shown_old shown_new
    cur="$(conf_get "$key")"
    if [ "$cur" = "$val" ]; then
        skip "$step" "$key already set"
        return 0
    fi
    CHANGES=$((CHANGES + 1))
    shown_old="${cur:-<unset>}"; shown_new="$val"
    if is_secret_key "$key"; then shown_old="********"; shown_new="********"; fi
    if [ "$DRY_RUN" = 1 ]; then
        log DIFF "$step" "batocera.conf $key: $shown_old -> $shown_new"
        return 0
    fi
    backup_file "$CONF"
    if [ -z "$ROOT" ] && command -v batocera-settings-set >/dev/null 2>&1; then
        batocera-settings-set "$key" "$val" || die "$step" "batocera-settings-set $key failed"
    else
        kv_set "$CONF" "$key" "$val" || die "$step" "cannot set $key"
    fi
    ok "$step" "$key = $shown_new"
}

# Add or remove one word from a space-separated batocera.conf list (system.services).
conf_list_add() {
    local step="$1" key="$2" word="$3" cur new
    cur="$(conf_get "$key")"
    case " $cur " in *" $word "*) skip "$step" "$word already in $key"; return 0 ;; esac
    new="$(echo "$cur $word" | xargs)"
    set_conf "$step" "$key" "$new"
}

conf_list_remove() {
    local step="$1" key="$2" word="$3" cur new w
    cur="$(conf_get "$key")"
    case " $cur " in *" $word "*) ;; *) return 0 ;; esac
    new=""
    for w in $cur; do [ "$w" = "$word" ] || new="$new $w"; done
    set_conf "$step" "$key" "$(echo "$new" | xargs)"
}

cleanup_tmp() { rm -rf "$TMPD"; }
