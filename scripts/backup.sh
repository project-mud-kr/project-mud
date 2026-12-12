#!/usr/bin/env bash
set -euo pipefail
umask 077
export LC_ALL=C

db=${1:-${MUD_DB:-}}
backup_dir=${2:-${MUD_BACKUP_DIR:-}}
if [[ $# -gt 2 || -z $db || -z $backup_dir || ! -s $db || ! -f $db ]]; then
    printf '%s\n' '사용법: bash scripts/backup.sh DB파일 백업폴더' >&2
    exit 1
fi

db=$(cd -- "$(dirname -- "$db")" && pwd -P)/$(basename -- "$db")
mkdir -p -- "$backup_dir"
cd -- "$backup_dir"
temp=$(mktemp -d .mud-backup-XXXXXXXX)
trap 'rm -f -- "$temp/snapshot.sqlite3"{,-wal,-shm,-journal} "$temp/restored.sqlite3"{,-wal,-shm,-journal}; rmdir -- "$temp"' EXIT

sqlite3 -batch -bail -readonly -cmd '.timeout 10000' "$db" ".backup '$temp/snapshot.sqlite3'"
# 백업 하나만 옮겨도 복원할 수 있게 SQLite 변경 기록을 파일에 합친다.
sqlite3 -batch -bail "$temp/snapshot.sqlite3" 'PRAGMA journal_mode=DELETE;' >/dev/null
sqlite3 -batch -bail "$temp/restored.sqlite3" ".restore '$temp/snapshot.sqlite3'"
check=$(sqlite3 -batch -bail "$temp/restored.sqlite3" 'PRAGMA quick_check;')
if [[ ${check%$'\r'} != ok ]]; then
    printf '%s\n' '백업 복원 검사에 실패했습니다.' >&2
    exit 1
fi

stamp=$(date -u +%Y%m%dT%H%M%S%NZ)
backup="mud-$stamp-${temp#.mud-backup-}.sqlite3"
mv -T -- "$temp/snapshot.sqlite3" "$backup"

# 파일 이름의 UTC 시각으로 정렬하고 앞의 오래된 백업부터 지운다.
shopt -s nullglob
backups=()
for file in mud-*.sqlite3; do
    if [[ $file =~ ^mud-[0-9]{8}T[0-9]{15}Z-[a-zA-Z0-9]{8}\.sqlite3$ && -f $file && ! -L $file ]]; then
        backups+=("$file")
    fi
done
excess=$((${#backups[@]} - 7))
if (( excess > 0 )); then
    rm -f -- "${backups[@]:0:excess}"
fi
printf '백업 완료 %s\n' "$backup"
