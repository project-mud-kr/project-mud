#!/usr/bin/env bash
set -euo pipefail
umask 077

backup=${1:-}
db=${2:-${MUD_DB:-}}
if [[ $# -gt 2 || ! -s $backup || ! -f $backup || -z $db ]]; then
    printf '%s\n' '사용법: bash scripts/restore.sh 백업파일 DB파일' >&2
    exit 1
fi
if [[ -L $db || ( -e $db && ! -f $db ) || $backup -ef $db ]]; then
    printf '%s\n' '일반 파일 경로에 복원하세요. 백업과 복원 대상은 서로 달라야 합니다.' >&2
    exit 1
fi

before="$db.before-restore"
if [[ -e $before || -L $before ]]; then
    printf '%s\n' '이전 복원 전 사본을 다른 이름으로 보관한 뒤 다시 실행하세요.' >&2
    exit 1
fi
for extra in "$db-wal" "$db-shm" "$db-journal"; do
    if [[ -e $extra || -L $extra ]]; then
        printf '%s\n' 'SQLite 보조 파일이 남아 있습니다. DB를 사용하는 작업을 정상 종료한 뒤 확인하세요.' >&2
        exit 1
    fi
done

backup=$(cd -- "$(dirname -- "$backup")" && pwd -P)/$(basename -- "$backup")
db_name=$(basename -- "$db")
cd -- "$(dirname -- "$db")"
db="./$db_name"
before="$db.before-restore"
temp=$(mktemp -d .mud-restore-XXXXXXXX)
trap 'rm -f -- "$temp/replacement.sqlite3"{,-wal,-shm,-journal}; rmdir -- "$temp"' EXIT

sqlite3 -batch -bail -readonly "$backup" ".backup '$temp/replacement.sqlite3'"
sqlite3 -batch -bail "$temp/replacement.sqlite3" 'PRAGMA journal_mode=DELETE;' >/dev/null
check=$(sqlite3 -batch -bail "$temp/replacement.sqlite3" 'PRAGMA quick_check;')
if [[ ${check%$'\r'} != ok ]]; then
    printf '%s\n' '복원할 파일이 검사에 실패했습니다.' >&2
    exit 1
fi

if [[ -f $db ]]; then
    chmod --reference="$db" "$temp/replacement.sqlite3"
    # 기존 파일과 같은 내용을 가리키는 이름을 만든 뒤 DB 파일을 교체한다.
    ln -T -- "$db" "$before"
    mv -fT -- "$temp/replacement.sqlite3" "$db"
else
    ln -T -- "$temp/replacement.sqlite3" "$db"
fi
printf '복원 완료 %s\n' "$db_name"
