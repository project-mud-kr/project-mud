"""미끼 명단의 값이 서비스에 들어오면 알아채는 확인기.

서비스가 지킬 응답 규칙:
- 미끼 값이 들어와도 겉으로는 진짜 값이 틀렸을 때와 같은 응답을 돌려준다.
- 경보는 뒤에서만 울린다. 판정 결과를 응답 내용이나 응답 시간으로 드러내지 않는다.
- 경보 뒤에는 계정 잠금, 키 교체, 묶음 다시 봉인이 따라와야 의미가 있다.
확인기와 그 대장은 자료 서버와 다른 곳에 둔다.
"""

import argparse
from collections import deque
import csv
import hmac
import json
import os
from pathlib import Path
import random
import re
import secrets
import sys
from time import time

from . import keymix


FORMAT = 'mud-honeycheck'
RESULTS = ('decoy', 'known', 'unknown')


def normalize(value):
    """공백과 하이픈을 빼고 소문자로 바꾼다. 대장을 만들 때와 판정할 때 같은 함수를 쓴다."""
    return re.sub(r'[\s-]', '', value).lower()


def identifier_digest(check_key, column, value):
    """정규화한 식별값의 확인기 대장용 해시를 만든다."""
    # 칸 이름과 값에 길이를 붙여 이어서 둘의 경계가 섞이지 않게 한다.
    return hmac.digest(check_key, bytes(keymix._encoded([column, normalize(value)])), 'sha256').hex()


_digest = identifier_digest


def _roster(store, key, columns):
    """키 하나에 속한 명단에서 고른 칸의 값을 행 순서대로 돌려준다."""
    indexes, values = [], []

    def on_header(fields):
        if missing := [name for name in columns if name not in fields]:
            raise ValueError(f'묶음에 없는 식별 칸이 {len(missing)}개 있습니다.')
        indexes.extend(fields.index(name) for name in columns)

    count, valid = keymix.inspect(store, key, on_header,
                                  lambda _position, row, _tag: values.append([row[i] for i in indexes]))
    if not valid or not count:
        raise ValueError('이 묶음의 키가 아니거나 봉인이 맞지 않는 키가 있습니다.')
    return values


def _dump(create, path, data):
    with create(path) as stream:
        json.dump(data, stream, separators=(',', ':'))
        stream.write('\n')


def build(store, key_dir, real_key_file, columns, out, check_key_file, map_out, *, real_out=None):
    """미끼 명단의 식별값 해시만 담은 대장을 만든다. 미끼 명단 수를 돌려준다."""
    columns = list(columns)
    if not columns or len(set(columns)) != len(columns):
        raise ValueError('식별 칸을 서로 다른 이름으로 하나 이상 고르세요.')
    check_key = keymix._key(check_key_file)
    real_key = keymix._key(real_key_file)
    # 진짜 키는 파일 이름이 아니라 내용으로 가려낸다.
    others = [(path, key) for path in sorted(p for p in key_dir.iterdir() if p.is_file())
              if not hmac.compare_digest(key := keymix._key(path), real_key)]
    if not others:
        raise ValueError('키 폴더에 미끼 키가 없습니다.')
    if any(hmac.compare_digest(key, check_key) for _, key in [*others, (None, real_key)]):
        raise ValueError('확인기 전용 키는 묶음의 키와 달라야 합니다.')

    def digests(key):
        return [identifier_digest(check_key, name, value)
                for row in _roster(store, key, columns) for name, value in zip(columns, row)]

    blank = {identifier_digest(check_key, name, '') for name in columns}
    real = set(digests(real_key))
    lists, names = {}, {}
    for path, key in others:
        label = secrets.token_hex(8)
        while label in lists:
            label = secrets.token_hex(8)
        # 중복을 줄이지 않는다. 꼬리표마다 건수가 같아야 건수로 명단을 가를 수 없다.
        lists[label] = sorted(digests(key))
        names[label] = path.name
        if (real - blank).intersection(lists[label]):
            raise ValueError('미끼 명단과 진짜 명단에 같은 식별값이 있습니다. 사람마다 다른 칸을 고르세요.')
    with keymix._outputs() as (create, _):
        # 꼬리표 순으로 적어 키 파일 이름의 순서가 대장에 남지 않게 한다.
        _dump(create, out, {'format': FORMAT, 'version': 1, 'columns': columns,
                            'lists': dict(sorted(lists.items()))})
        _dump(create, map_out, dict(sorted(names.items())))
        if real_out is not None:
            _dump(create, real_out, {'format': FORMAT + '-known', 'version': 1, 'columns': columns,
                                     'values': sorted(real - blank)})
    return len(lists)


def read_events(log):
    """확인기 기록의 JSON 줄을 읽는다."""
    with log.open(encoding='utf-8') as stream:
        return [json.loads(line) for line in stream if line.strip()]


def miss_burst(times, now, window=600.0, threshold=20):
    """최근 window초 안에 '없는 고객' 판정이 threshold건 이상이면 참."""
    return sum(now - window < moment <= now for moment in times) >= threshold


class Checker:
    """서비스가 로그인·조회·재설정 요청마다 check를 부른다."""

    def __init__(self, ledger, check_key_file, *, known=None, log=None, window=600.0, threshold=20):
        data = json.loads(ledger.read_text(encoding='utf-8'))
        if data.get('format') != FORMAT or data.get('version') != 1:
            raise ValueError('대장 파일의 형식을 확인하세요.')
        self._check_key = keymix._key(check_key_file)
        self.columns = data['columns']
        self._labels = {value: label for label, values in data['lists'].items() for value in values}
        self._known = frozenset()
        if known is not None:
            listed = json.loads(known.read_text(encoding='utf-8'))
            if listed.get('format') != FORMAT + '-known' or listed.get('columns') != self.columns:
                raise ValueError('진짜 명단 해시 파일이 이 대장과 맞지 않습니다.')
            self._known = frozenset(listed['values'])
        self._blank = {identifier_digest(self._check_key, name, '') for name in self.columns}
        self._log = log
        self.window, self.threshold = window, threshold
        self._misses = deque(maxlen=threshold)

    def check(self, column, value):
        """'decoy', 'known', 'unknown' 중 하나를 돌려준다. 값은 어디에도 적지 않는다.

        진짜 명단 해시 파일을 주지 않으면 미끼가 아닌 값은 모두 'unknown'이다.
        """
        if column not in self.columns:
            raise ValueError('대장을 만들 때 고르지 않은 칸입니다.')
        digest = identifier_digest(self._check_key, column, value)
        # 세 결과가 같은 길을 지난다. 조회 두 번과 기록 한 줄을 항상 한다.
        label = self._labels.get(digest, '')
        known = digest in self._known
        if digest in self._blank:
            label = ''
        result = RESULTS[0 if label else 1 if known else 2]
        now = time()
        if result == 'unknown':
            self._misses.append(now)
        if self._log is not None:
            # 기록에는 시각, 결과, 칸 이름, 꼬리표만 적는다. 값과 접속 주소는 적지 않는다.
            line = json.dumps({'time': now, 'result': result, 'column': column, 'label': label})
            # ponytail: 요청마다 한 줄씩 늘어난다. 기록이 커지면 날짜별로 파일을 나눈다.
            with self._log.open('a', encoding='utf-8', newline='\n') as stream:
                stream.write(line + '\n')
        return result

    def miss_alarm(self, now=None):
        """이 확인기가 본 '없는 고객' 판정이 짧은 시간에 몰렸는지 알려 준다."""
        return miss_burst(self._misses, time() if now is None else now, self.window, self.threshold)


def simulate(runs=10_000, seed=141, key_counts=(2, 5, 10, 50), threshold=20, window=600.0,
             spaces=(100, 10_000, 1_000_000, 3_628_800)):
    """맞춰 보기 공격을 닫힌 식과 무작위 모의로 계산한다.

    미끼 키: 도둑은 키 K개를 모두 가졌고 어느 것이 진짜인지 모른다. 명단을 무작위 순서로
    하나씩 골라 한 건을 서비스에 넣어 본다. 확인기는 첫 경보에 바로 잠근다.
    조합 키: 후보 N개 중 하나만 맞고, 도둑은 겹치지 않게 무작위 순서로 시험한다. 틀린 후보의
    값은 모두 '없는 고객'으로 판정되고, 시간 창 안의 t번째 '없는 고객'에서 경보가 울린다.
    """
    rng = random.Random(seed)
    decoy_keys = []
    for count in key_counts:
        positions = [rng.randrange(count) + 1 for _ in range(runs)]
        first = sum(position == 1 for position in positions) / runs
        decoy_keys.append({
            'keys': count,
            'tries_without_checker_max': count,
            'tries_without_checker_mean': (count + 1) / 2,
            'tries_without_checker_mean_simulated': sum(positions) / runs,
            'found_before_alarm': 1 / count,
            'found_before_alarm_simulated': first,
            'caught_on_first_try': (count - 1) / count,
            'caught_on_first_try_simulated': 1 - first,
        })
    combo = []
    for size in spaces:
        found = sum(rng.randrange(size) + 1 <= threshold for _ in range(runs)) / runs
        combo.append({
            'candidates': size,
            'found_before_alarm': min(1.0, threshold / size),
            'found_before_alarm_simulated': found,
            # 문턱 아래로 천천히 시험하면 경보가 울리지 않는다. 그때 걸리는 평균 날수.
            'slow_search_mean_days': size / 2 / max(threshold - 1, 1) * window / 86_400,
        })
    return {'runs': runs, 'seed': seed, 'decoy_keys': decoy_keys,
            'combo': {'threshold': threshold, 'window_seconds': window, 'rows': combo}}


def main(argv=None):
    parser = argparse.ArgumentParser(description='미끼 명단의 값이 서비스에 들어오면 알아채는 확인기입니다.')
    commands = parser.add_subparsers(dest='command', required=True)
    make = commands.add_parser('make-key', help='확인기 전용 32바이트 키를 만듭니다.')
    make.add_argument('--out', type=Path, required=True)
    build_cmd = commands.add_parser('build', help='미끼 명단의 식별값 해시로 대장을 만듭니다.')
    for option in ('--store', '--key-dir', '--real-key-file', '--out', '--check-key-file', '--map-out'):
        build_cmd.add_argument(option, type=Path, required=True)
    build_cmd.add_argument('--id-columns', nargs='+', required=True, metavar='칸')
    build_cmd.add_argument('--real-out', type=Path,
                           help='진짜 명단 식별값의 해시를 따로 씁니다. 민감한 파일입니다.')
    check_cmd = commands.add_parser('check', help='값 하나를 판정합니다.')
    check_cmd.add_argument('--ledger', type=Path, required=True)
    check_cmd.add_argument('--check-key-file', type=Path, required=True)
    check_cmd.add_argument('--column', required=True)
    check_cmd.add_argument('--value', help='생략하면 표준 입력의 첫 줄을 읽습니다.')
    check_cmd.add_argument('--known', type=Path, help='build --real-out으로 만든 파일.')
    check_cmd.add_argument('--log', type=Path, help='판정 기록을 덧붙일 파일.')
    monitor = commands.add_parser('miss-monitor', help="'없는 고객' 판정이 몰렸는지 기록에서 확인합니다.")
    monitor.add_argument('--log', type=Path, required=True)
    monitor.add_argument('--window', type=float, default=600.0, help='살펴볼 시간(초). 기본 600.')
    monitor.add_argument('--threshold', type=int, default=20, help='경보를 울릴 건수. 기본 20.')
    sim = commands.add_parser('simulate', help='맞춰 보기 공격의 확률을 계산하고 모의합니다.')
    sim.add_argument('--runs', type=int, default=10_000)
    sim.add_argument('--seed', type=int, default=141)
    sim.add_argument('--threshold', type=int, default=20)
    args = parser.parse_args(argv)

    try:
        match args.command:
            case 'make-key':
                with os.fdopen(keymix._private_fd(args.out), 'wb') as stream:
                    stream.write(secrets.token_bytes(keymix.KEY_SIZE))
                print('확인기 전용 키를 만들었습니다.')
            case 'build':
                count = build(args.store, args.key_dir, args.real_key_file, args.id_columns, args.out,
                              args.check_key_file, args.map_out, real_out=args.real_out)
                print(f'미끼 명단 {count}개를 대장에 넣었습니다.')
            case 'check':
                checker = Checker(args.ledger, args.check_key_file, known=args.known, log=args.log)
                value = args.value if args.value is not None else sys.stdin.readline().rstrip('\r\n')
                print(checker.check(args.column, value))
            case 'miss-monitor':
                if args.window <= 0 or args.threshold < 1:
                    raise ValueError('시간과 건수는 0보다 커야 합니다.')
                times = [event['time'] for event in read_events(args.log) if event['result'] == 'unknown']
                alarm = miss_burst(times, time(), args.window, args.threshold)
                print("경보: '없는 고객' 조회가 몰렸습니다." if alarm else '이상 없음.')
                return int(alarm)
            case 'simulate':
                if args.runs < 1 or args.threshold < 1:
                    raise ValueError('모의 횟수와 문턱값은 1 이상이어야 합니다.')
                print(json.dumps(simulate(args.runs, args.seed, threshold=args.threshold),
                                 ensure_ascii=False, indent=2))
    except (OSError, UnicodeError, csv.Error, json.JSONDecodeError, KeyError, TypeError, AttributeError):
        parser.exit(2, '파일을 읽거나 저장할 수 없습니다. 형식, 권한, 기존 파일을 확인하세요.\n')
    except ValueError as error:
        parser.exit(2, f'{error}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
