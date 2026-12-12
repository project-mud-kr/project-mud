#!/usr/bin/env bash
set -euo pipefail

log_dir=${1:-${MUD_LOG_DIR:-}}
keep_days=${2:-${MUD_LOG_KEEP_DAYS:-30}}
if [[ $# -gt 2 || ! -d $log_dir || ! $keep_days =~ ^[1-9][0-9]{0,5}$ ]]; then
    printf '%s\n' '사용법: bash scripts/prune_logs.sh 로그폴더 보존일수' >&2
    exit 1
fi

cd -- "$log_dir"
if [[ $(pwd -P) == / ]]; then
    printf '%s\n' '로그를 저장한 폴더를 지정하세요.' >&2
    exit 1
fi
find . -maxdepth 1 -type f \( -name '*.log' -o -name '*.log.*' \) \
    -mmin "+$((keep_days * 1440 - 1))" -delete
