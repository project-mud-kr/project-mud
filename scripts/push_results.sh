#!/usr/bin/env bash
set -euo pipefail

target=${MUD_RESULTS_DEST:-}
if [[ ! $target =~ ^([a-zA-Z0-9_][a-zA-Z0-9_.-]*@)?[a-zA-Z0-9][a-zA-Z0-9.-]*:/[a-zA-Z0-9_./-]+/$ ]]; then
    printf '%s\n' 'MUD_RESULTS_DEST에 SSH 대상과 절대 폴더 경로를 지정하세요.' >&2
    exit 1
fi

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
results="$root/results"
if [[ ! -d $results || -L $results ]]; then
    printf '%s\n' '프로젝트에 실제 results 폴더가 있어야 합니다.' >&2
    exit 1
fi

cd -- "$results"
shopt -s nullglob
files=()
for file in ./*.json; do
    if [[ -f $file && ! -L $file ]]; then
        files+=("$file")
    fi
done
if (( ${#files[@]} == 0 )); then
    printf '%s\n' '전송할 결과 JSON이 없습니다.' >&2
    exit 1
fi

rsync -t -e ssh --protect-args -- "${files[@]}" "$target"
