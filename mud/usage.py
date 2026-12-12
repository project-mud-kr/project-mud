"""대시보드 조회수와 공개 저장소 지표를 집계한다."""

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
import json
import os
import re
import sqlite3
import sys
from urllib.request import ProxyHandler, Request, build_opener

from .storage import DATA, RESULTS, write_json


DB_PATH = DATA / 'usage.sqlite3'
_KST = timezone(timedelta(hours=9))
_BOT_MARKERS = ('bot', 'spider', 'crawl', 'curl', 'python-requests', 'uptime', 'monitor')
_REPO_PATTERN = re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+')
_MAX_RESPONSE_BYTES = 256 * 1024
_GITHUB_FIELDS = {'stars': 'stargazers_count', 'forks': 'forks_count',
                  'watchers': 'subscribers_count'}


def korea_date(now=None):
    return (now if now is not None else datetime.now(_KST)).astimezone(_KST).date()


def is_automated(user_agent):
    user_agent = user_agent.lower()
    return any(marker in user_agent for marker in _BOT_MARKERS)


def record_view(day):
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    os.close(os.open(DB_PATH, os.O_CREAT | os.O_WRONLY, 0o600))
    with closing(sqlite3.connect(DB_PATH)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS daily_views ('
                   'day TEXT PRIMARY KEY, count INTEGER NOT NULL) WITHOUT ROWID')
        db.execute(
            'INSERT INTO daily_views (day, count) VALUES (?, 1) '
            'ON CONFLICT(day) DO UPDATE SET count = count + 1',
            (day.isoformat(),),
        )


def read_views():
    try:
        with closing(sqlite3.connect(DB_PATH.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            return dict(db.execute('SELECT day, count FROM daily_views'))
    except (OSError, sqlite3.Error):
        return {}


def _github_metrics(repo):
    from .collector import NetworkDeadline, PublicHTTPSHandler, ReturnHTTPResponse

    deadline = NetworkDeadline(10)
    opener = build_opener(ProxyHandler({}), PublicHTTPSHandler(deadline), ReturnHTTPResponse())
    request = Request(
        f'https://api.github.com/repos/{repo}',
        headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'project-mud-usage'},
    )
    with opener.open(request, timeout=10) as response:
        if response.status != 200:
            raise ValueError('GitHub 응답 실패')
        body = response.read(_MAX_RESPONSE_BYTES + 1)
    deadline.remaining()
    if len(body) > _MAX_RESPONSE_BYTES:
        raise ValueError('응답 크기 초과')
    payload = json.loads(body)
    if not isinstance(payload, dict):
        raise ValueError('잘못된 응답 형식')
    metrics = {key: payload.get(field) for key, field in _GITHUB_FIELDS.items()}
    if any(type(value) is not int or value < 0 for value in metrics.values()):
        raise ValueError('잘못된 집계 값')
    return {'date': korea_date().isoformat(), **metrics}


def main(argv=None):
    parser = argparse.ArgumentParser(description='GitHub 공개 지표를 모읍니다.')
    parser.add_argument('command', choices=['collect'])
    parser.parse_args(argv)

    repo = os.environ.get('MUD_GITHUB_REPO')
    if repo is None:
        return 0
    if not _REPO_PATTERN.fullmatch(repo) or {'.', '..'}.intersection(repo.split('/')):
        print('MUD_GITHUB_REPO에 owner/name 형식을 사용하세요.', file=sys.stderr)
        return 1
    try:
        write_json(RESULTS / 'usage.json', _github_metrics(repo))
    except (OSError, HTTPException, ValueError, RecursionError):
        print('GitHub 공개 지표를 저장하지 못했습니다.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
