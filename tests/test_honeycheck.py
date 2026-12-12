import csv
import hmac
import json
import secrets

import pytest

from mud import honeycheck, keymix
from mud.generator import DISTRIBUTIONS, sample_chunk
from mud.storage import read_json

COLUMNS = ['phone', 'email', 'account']
FIELDS = ['email', 'phone', 'name', 'account', 'birth_date', 'rrn_masked']
KEYS = 4


def read_rows(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.reader(stream))


def roster(store, key_file):
    """키 하나로 열리는 명단을 칸 이름이 붙은 행으로 돌려준다."""
    header, rows = [], []
    keymix.inspect(store, keymix._key(key_file), header.extend, lambda _p, row, _t: rows.append(row))
    return [dict(zip(header, row)) for row in rows]


@pytest.fixture
def sealed(workdir):
    source, store, keys = workdir / 'source.csv', workdir / 'store.csv', workdir / 'keys'
    sample_chunk(60, 0, 73, read_json(DISTRIBUTIONS)).select(FIELDS).write_csv(source)
    real = keymix.seal(source, store, KEYS, keys, seed=80)
    return store, keys, real, [path for path in keys.iterdir() if path != real]


@pytest.fixture
def built(sealed, workdir, capsys):
    store, keys, real, _ = sealed
    paths = {name: workdir / 'checker' / f'{name}' for name in ('check.key', 'ledger.json', 'map.json', 'known.json')}
    paths['check.key'].parent.mkdir()
    assert honeycheck.main(['make-key', '--out', str(paths['check.key'])]) == 0
    assert honeycheck.main([
        'build', '--store', str(store), '--key-dir', str(keys), '--real-key-file', str(real),
        '--id-columns', *COLUMNS, '--out', str(paths['ledger.json']),
        '--check-key-file', str(paths['check.key']), '--map-out', str(paths['map.json']),
        '--real-out', str(paths['known.json']),
    ]) == 0
    assert capsys.readouterr().out.endswith(f'미끼 명단 {KEYS - 1}개를 대장에 넣었습니다.\n')
    return paths


def test_every_decoy_row_is_flagged_and_real_rows_are_not(sealed, built, workdir):
    store, _, real, decoys = sealed
    log = workdir / 'events.jsonl'
    checker = honeycheck.Checker(built['ledger.json'], built['check.key'], known=built['known.json'], log=log)
    plain = honeycheck.Checker(built['ledger.json'], built['check.key'])
    names = json.loads(built['map.json'].read_text(encoding='utf-8'))
    assert sorted(names.values()) == sorted(path.name for path in decoys)

    values = set()
    for path in decoys:
        for row in roster(store, path):
            for column in COLUMNS:
                assert checker.check(column, row[column]) == 'decoy'
                values.add(row[column])
        # 하이픈과 대소문자를 바꿔 넣어도 같은 판정이 나온다.
        assert checker.check('phone', f' {row["phone"].replace("-", "")} ') == 'decoy'
        assert checker.check('email', row['email'].upper()) == 'decoy'
    for row in roster(store, real):
        for column in COLUMNS:
            assert checker.check(column, row[column]) == 'known'
            assert plain.check(column, row[column]) == 'unknown'
            values.add(row[column])
    assert checker.check('phone', '010-0000-0000') == 'unknown'
    assert checker.check('email', '') == 'unknown'
    with pytest.raises(ValueError):
        checker.check('name', '아무개')

    # 기록에는 시각, 결과, 칸 이름, 꼬리표만 있고 값은 없다.
    text = log.read_text(encoding='utf-8')
    events = honeycheck.read_events(log)
    assert all(set(event) == {'time', 'result', 'column', 'label'} for event in events)
    alarms = [event for event in events if event['result'] == 'decoy']
    assert len(alarms) == (60 * len(COLUMNS) + 2) * len(decoys)
    assert {event['label'] for event in alarms} == set(names)
    assert all(not event['label'] for event in events if event['result'] != 'decoy')
    assert not any(value in text for value in values)


def test_ledger_reveals_no_values_keys_or_roles(sealed, built):
    store, keys, real, decoys = sealed
    text = built['ledger.json'].read_text(encoding='utf-8')
    ledger = json.loads(text)
    lowered = text.lower()
    for word in ('real', 'decoy', 'key', 'true', 'false', '진짜', '미끼'):
        assert word not in lowered
    for path in keys.iterdir():
        assert path.name not in text and path.stem not in text
        assert path.read_bytes().hex() not in lowered
    assert built['check.key'].read_bytes().hex() not in lowered
    for row in read_rows(store)[1:]:
        assert not any(value and value in text for value in row)

    # 꼬리표마다 건수가 같고, 꼬리표는 미끼 키 수만큼만 있다.
    lists = ledger['lists']
    assert len(lists) == len(decoys) == KEYS - 1
    assert {len(values) for values in lists.values()} == {60 * len(COLUMNS)}
    assert list(lists) == sorted(lists) and all(values == sorted(values) for values in lists.values())

    # 진짜 명단의 값은 대장에 없다. 그래서 대장만으로는 진짜 키를 고를 수 없다.
    check_key = built['check.key'].read_bytes()
    listed = {value for values in lists.values() for value in values}
    for row in roster(store, real):
        for column in COLUMNS:
            assert honeycheck._digest(check_key, column, row[column]) not in listed
    known = json.loads(built['known.json'].read_text(encoding='utf-8'))
    assert len(known['values']) == 60 * len(COLUMNS) and not listed.intersection(known['values'])


def test_build_rejects_wrong_inputs(sealed, built, workdir, capsys, monkeypatch):
    store, keys, real, decoys = sealed

    def run(**changes):
        options = {'--store': store, '--key-dir': keys, '--real-key-file': real, '--out': workdir / 'new.json',
                   '--check-key-file': built['check.key'], '--map-out': workdir / 'new-map.json', **changes}
        columns = options.pop('--id-columns', COLUMNS)
        with pytest.raises(SystemExit) as stopped:
            honeycheck.main(['build', *(str(part) for pair in options.items() for part in pair),
                             '--id-columns', *columns])
        assert stopped.value.code == 2
        assert not (workdir / 'new.json').exists() and not (workdir / 'new-map.json').exists()
        return capsys.readouterr().err

    stray = workdir / 'stray.key'
    stray.write_bytes(secrets.token_bytes(32))
    secret = stray.read_bytes().hex()
    assert secret not in run(**{'--real-key-file': stray})
    assert '식별 칸' in run(**{'--id-columns': ['phone', 'nickname']})
    assert run(**{'--out': built['ledger.json']})
    # 미끼 명단의 값이 진짜 명단에도 있으면 진짜 고객에게 거짓 경보가 울리므로 거절한다.
    monkeypatch.setattr(honeycheck, '_roster', lambda *_: [['같은 값']])
    assert '같은 식별값' in run(**{'--id-columns': ['name']})


def test_miss_monitor_threshold(built, workdir, capsys, monkeypatch):
    assert not honeycheck.miss_burst([100.0] * 19, 100.0)
    assert honeycheck.miss_burst([100.0] * 20, 100.0)
    assert not honeycheck.miss_burst([100.0] * 20, 700.0)
    assert honeycheck.miss_burst([1.0, 2.0, 3.0], 3.0, window=2.5, threshold=3)
    assert not honeycheck.miss_burst([1.0, 2.0, 3.0], 3.0, window=2.0, threshold=3)

    monkeypatch.setattr(honeycheck, 'time', lambda: 1000.0006)
    log = workdir / 'misses.jsonl'
    checker = honeycheck.Checker(built['ledger.json'], built['check.key'], log=log, threshold=5)
    for number in range(4):
        assert checker.check('phone', f'010-9999-000{number}') == 'unknown'
    assert not checker.miss_alarm()
    checker.check('phone', '010-9999-0004')
    assert checker.miss_alarm()
    assert not checker.miss_alarm(now=checker._misses[-1] + 601)

    arguments = ['miss-monitor', '--log', str(log)]
    assert honeycheck.main([*arguments, '--threshold', '5']) == 1
    assert honeycheck.main(arguments) == 0
    assert capsys.readouterr().out == "경보: '없는 고객' 조회가 몰렸습니다.\n이상 없음.\n"


def test_cli_check_reads_value_without_echo(sealed, built, workdir, capsys, monkeypatch):
    store, _, _, decoys = sealed
    phone = roster(store, decoys[0])[0]['phone']
    base = ['check', '--ledger', str(built['ledger.json']), '--check-key-file', str(built['check.key']),
            '--column', 'phone', '--log', str(workdir / 'cli.jsonl')]
    assert honeycheck.main([*base, '--value', phone]) == 0
    monkeypatch.setattr('sys.stdin', __import__('io').StringIO('010-0000-0000\n'))
    assert honeycheck.main(base) == 0
    assert capsys.readouterr().out == 'decoy\nunknown\n'
    assert phone not in (workdir / 'cli.jsonl').read_text(encoding='utf-8')


def test_simulation_matches_closed_form():
    result = honeycheck.simulate()
    assert [row['keys'] for row in result['decoy_keys']] == [2, 5, 10, 50]
    for row in result['decoy_keys']:
        count = row['keys']
        assert row['found_before_alarm'] == pytest.approx(1 / count)
        assert row['caught_on_first_try'] == pytest.approx((count - 1) / count)
        assert row['found_before_alarm_simulated'] == pytest.approx(1 / count, abs=0.02)
        assert row['caught_on_first_try_simulated'] == pytest.approx((count - 1) / count, abs=0.02)
        assert row['tries_without_checker_mean_simulated'] == pytest.approx((count + 1) / 2, rel=0.03)
    for row in result['combo']['rows']:
        expected = min(1.0, 20 / row['candidates'])
        assert row['found_before_alarm'] == pytest.approx(expected)
        assert row['found_before_alarm_simulated'] == pytest.approx(expected, abs=0.02)
    assert honeycheck.simulate(200, 7, (3,), 50, spaces=(10,))['combo']['rows'][0]['found_before_alarm'] == 1.0
    assert honeycheck.simulate() == result


def test_limit_planted_record_finds_real_key_offline(workdir):
    """한계 재현: 도둑이 미리 넣어 둔 자기 기록 하나로 진짜 키를 찾는다. 확인기는 이것을 막지 못한다."""
    source, store, keys = workdir / 'source.csv', workdir / 'store.csv', workdir / 'keys'
    frame = sample_chunk(60, 0, 73, read_json(DISTRIBUTIONS)).select(FIELDS)
    # 도둑이 자료를 훔치기 전에 가입해 둔 기록. 값은 도둑이 이미 안다.
    planted = sample_chunk(1, 500, 999, read_json(DISTRIBUTIONS)).select(FIELDS)
    frame.vstack(planted).sample(fraction=1.0, shuffle=True, seed=5).write_csv(source)
    mine = planted.row(0, named=True)
    real = keymix.seal(source, store, 10, keys, seed=80)

    log = workdir / 'events.jsonl'
    ledger, check_key = workdir / 'ledger.json', workdir / 'check.key'
    check_key.write_bytes(secrets.token_bytes(32))
    honeycheck.build(store, keys, real, COLUMNS, ledger, check_key, workdir / 'map.json')
    checker = honeycheck.Checker(ledger, check_key, log=log)

    # 여기부터 도둑이 하는 일. 훔친 묶음과 키 파일만 쓰고 서비스에는 한 번도 묻지 않는다.
    header, *rows = read_rows(store)
    fields = header[:-1]
    row, = [row for row in rows if row[fields.index('phone')] == mine['phone']]
    payload = keymix._encoded(fields) + keymix._encoded(row[:-1])
    found = [path for path in sorted(keys.iterdir())
             if hmac.compare_digest(keymix._tag(path.read_bytes(), payload).hex(), row[-1])]

    assert found == [real]
    assert not log.exists() and not checker.miss_alarm()
