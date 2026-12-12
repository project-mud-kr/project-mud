from collections import Counter
import csv
import hashlib
import hmac
import json
import os
import re
import secrets
import stat

import polars as pl
import pytest

from mud import canary, keymix
from mud.__main__ import main as mud_main
from mud.generator import DISTRIBUTIONS, sample_chunk
from mud.profiles import load_profile
from mud.storage import CONFIGS, read_json


def read_rows(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.reader(stream))


def write_rows(path, rows):
    with path.open('w', encoding='utf-8', newline='') as stream:
        csv.writer(stream).writerows(rows)


@pytest.fixture
def source(workdir):
    path = workdir / 'source.csv'
    frame = sample_chunk(100, 0, 73, read_json(DISTRIBUTIONS))
    frame.select(['email', 'phone', 'name', 'account', 'birth_date', 'rrn_masked']).write_csv(path)
    return path


@pytest.fixture
def store(source, workdir, capsys):
    path, keys = workdir / 'store.csv', workdir / 'keys'
    raw = secrets.token_hex(16).encode('ascii')
    given = workdir / 'provided.key'
    with os.fdopen(keymix._private_fd(given), 'wb') as stream:
        stream.write(raw)
    assert mud_main(['keymix', 'seal', '--real', str(source), '--out', str(path), '--key-dir', str(keys),
                     '--keys', '3', '--real-key-file', str(given), '--seed', '80']) == 0
    output = capsys.readouterr()
    real, = [file for file in keys.iterdir() if file.name in output.out]
    assert output.out == f'진짜 키 파일은 {real.name}입니다.\n'
    assert not output.err and raw.decode() not in output.out
    assert real.read_bytes() == raw == given.read_bytes()
    return path, [real, *(file for file in keys.iterdir() if file != real)]


def test_rosters_and_key_files(source, store, workdir, capsys):
    path, keys = store
    assert len(keys) == 3
    assert all(re.fullmatch(r'key-[0-9a-f]{8}\.key', key.name) for key in keys)
    assert {key.stat().st_size for key in keys} == {32}
    assert len({key.stat().st_mtime_ns for key in keys}) == 1
    if os.name != 'nt':
        assert {stat.S_IMODE(key.stat().st_mode) for key in keys} == {0o600}

    header, *original = read_rows(source)
    positions = []
    for index, key in enumerate(keys):
        output = workdir / f'list-{index}.csv'
        assert keymix.main(['open', '--store', str(path), '--key-file', str(key), '--out', str(output)]) == 0
        assert capsys.readouterr() == ('봉인 맞음.\n', '')
        fields, *rows = read_rows(output)
        assert fields == header
        assert len(rows) == len(original)
        if index == 0:
            assert Counter(map(tuple, rows)) == Counter(map(tuple, original))
        else:
            for contact in ('phone', 'email', 'account'):
                column = header.index(contact)
                assert {row[column] for row in original}.isdisjoint(row[column] for row in rows)
        matches = set()
        assert keymix.inspect(path, key.read_bytes(), on_match=lambda i, row, tag: matches.add(i)) == (100, True)
        assert all(matches.isdisjoint(other) for other in positions)
        positions.append(matches)
    assert set.union(*positions) == set(range(300))
    unknown = workdir / 'unknown.key'
    unknown.write_bytes(secrets.token_bytes(32))
    output = workdir / 'unknown.csv'
    assert keymix.main(['open', '--store', str(path), '--key-file', str(unknown), '--out', str(output)]) == 1
    assert capsys.readouterr() == ('이 묶음의 키가 아님. 봉인 안 맞음.\n', '')
    assert read_rows(output) == [header]


@pytest.mark.parametrize('damage', ['change', 'delete', 'reorder', 'tag'])
def test_chain_damage_is_limited_to_affected_roster(store, damage):
    path, (real, *others) = store
    records = read_rows(path)
    picked = []
    keymix.inspect(path, real.read_bytes(), on_match=lambda i, row, tag: picked.append(i + 1))
    first, second = picked[:2]
    if damage == 'change':
        records[first][0] += ' 편집'
    elif damage == 'delete':
        records.pop(first)
    elif damage == 'tag':
        records[first][-1] = '망가진 표식'
    else:
        records[first], records[second] = records[second], records[first]
    write_rows(path, records)
    assert keymix.inspect(path, real.read_bytes()) == (100 if damage == 'reorder' else 99, False)
    assert all(keymix.inspect(path, key.read_bytes()) == (100, True) for key in others)


def test_hmac_encoding_preserves_boundaries_and_csv(workdir):
    source, store = workdir / 'input.csv', workdir / 'table.csv'
    fields = ['name', 'sido']
    row = ['가\r나', '다, "라"']
    write_rows(source, [fields, row])
    key = keymix.seal(source, store, 2, workdir / 'keys').read_bytes()
    payload = b''.join(len(raw).to_bytes(4, 'big') + raw for raw in (value.encode() for value in fields + row))
    tag = hmac.new(key, payload, hashlib.sha256).digest()[:16]
    initial = hmac.new(key, b'seal', hashlib.sha256).digest()
    expected = hmac.new(key, initial + tag, hashlib.sha256).hexdigest()
    assert len(read_json(store.with_suffix('.seals.json'))) == 2
    assert expected in read_json(store.with_suffix('.seals.json'))
    assert [*row, tag.hex()] in read_rows(store)
    assert keymix._encoded(['a', 'bc']) != keymix._encoded(['ab', 'c'])


def test_decoys_follow_compact_format(source, workdir):
    fields, *rows = read_rows(source)
    for row in rows:
        row[fields.index('phone')] = row[fields.index('phone')].replace('-', '')
        row[fields.index('birth_date')] = row[fields.index('birth_date')].replace('-', '/')
    write_rows(source, [fields, *rows])
    store, keys = workdir / 'store.csv', workdir / 'keys'
    real = keymix.seal(source, store, 2, keys)
    decoy, = [key for key in keys.iterdir() if key != real]
    out = workdir / 'list.csv'
    assert keymix.open_store(store, decoy.read_bytes(), out) == (100, True)
    for row in read_rows(out)[1:]:
        assert re.fullmatch(r'010\d{8}', row[fields.index('phone')])
        assert re.fullmatch(r'\d{4}/\d{2}/\d{2}', row[fields.index('birth_date')])


def test_split_join(workdir, store, capsys):
    _, (real, *_) = store
    pieces = workdir / 'pieces'
    parts = [str(pieces / f'part-{number}.key') for number in (3, 1, 2)]
    restored = workdir / 'joined.key'
    assert keymix.main(['split', '--key-file', str(real), '--parts', '3', '--out-dir', str(pieces)]) == 0
    for invalid in (parts[1:], [parts[0], parts[0], parts[1]]):
        with pytest.raises(SystemExit) as error:
            keymix.main(['join', '--parts', *invalid, '--out', str(restored)])
        assert error.value.code == 2 and not restored.exists()
    capsys.readouterr()
    assert keymix.main(['join', '--parts', *parts, '--out', str(restored)]) == 0
    assert capsys.readouterr() == ('', '')
    assert restored.read_bytes() == real.read_bytes()


@pytest.mark.parametrize('header,value,message', [
    ('private_column', '개인 값', '지원하지 않는 칸'),
    ('rrn_masked', '990101' + '-1' + '0' * 6, '완성된 주민등록번호'),
])
def test_rejects_unsafe_input(workdir, header, value, message):
    source, store = workdir / 'input.csv', workdir / 'table.csv'
    write_rows(source, [[header], [value]])
    with pytest.raises(ValueError, match=message):
        keymix.seal(source, store, 2, workdir / 'keys')
    assert not store.exists()


def test_failed_creation_keeps_existing_file(source, workdir):
    path = workdir / 'store.csv'
    seals = path.with_suffix('.seals.json')
    seals.write_text('기존 파일', encoding='utf-8')
    with pytest.raises(FileExistsError):
        keymix.seal(source, path, 2, workdir / 'keys')
    assert seals.read_text(encoding='utf-8') == '기존 파일'
    assert not path.exists() and not (workdir / 'keys').exists()


def test_email_canaries_in_every_roster(source, workdir, monkeypatch):
    monkeypatch.chdir(workdir)
    secret = secrets.token_hex(32)
    monkeypatch.setenv('MUD_HMAC_KEY', secret)
    monkeypatch.setenv('MUD_CANARY_DOMAIN', 'canary.example.org')
    path, keys = workdir / 'store.csv', workdir / 'keys'
    keymix.seal(source, path, 3, keys, canaries=2, seed=321)
    placements = set()
    for number, key in enumerate(sorted(keys.iterdir()), 1):
        addresses = []
        assert keymix.inspect(path, key.read_bytes(), on_match=lambda i, row, tag: addresses.append(row[0])) == (102, True)
        mine = [address for address in addresses if address.endswith('@canary.example.org')]
        assert len(mine) == 2
        assert canary.record_mail_hit(mine[0])
        entries = [canary.lookup(address) for address in mine]
        assert entries[0]['detection_count'] == 1
        placement, = {entry['placement'] for entry in entries}
        assert placement.endswith(f'-{number}')
        placements.add(placement)
    assert {placement.rsplit('-', 1)[1] for placement in placements} == {'1', '2', '3'}
    for ledger in canary.CANARY_DIR.glob('*/placement.jsonl'):
        text = ledger.read_text(encoding='utf-8')
        assert json.loads(text)['placement'] in placements
        assert all(value not in text for value in (secret, 'real', 'fake', '@canary.example.org'))


def test_failed_seal_revokes_new_canaries(source, workdir, monkeypatch):
    monkeypatch.chdir(workdir)
    monkeypatch.setenv('MUD_HMAC_KEY', secrets.token_hex(32))
    monkeypatch.setenv('MUD_CANARY_DOMAIN', 'canary.example.org')

    def no_key_file(_):
        raise PermissionError('키 파일을 만들 수 없습니다.')

    monkeypatch.setattr(keymix, '_private_fd', no_key_file)
    path = workdir / 'store.csv'
    with pytest.raises(PermissionError):
        keymix.seal(source, path, 2, workdir / 'keys', canaries=1, seed=321)
    assert not path.exists() and not path.with_suffix('.seals.json').exists()
    assert not list(canary.CANARY_DIR.glob('set-*'))
    with canary.HoneytokenStore()._connect() as db:
        assert [row[0] for row in db.execute('SELECT active FROM tokens')] == [0, 0]


def test_profile_canaries_keep_schema_and_placements(workdir, monkeypatch):
    from mud.honeytoken import get_hmac_key

    monkeypatch.setenv('MUD_HMAC_KEY', secrets.token_hex(32))
    spec = CONFIGS / 'profiles' / 'semiconductor_etch.json'
    profile = load_profile(spec)
    source, path, keys = workdir / 'input.csv', workdir / 'store.csv', workdir / 'keys'
    frame = profile.generate(30, 100)
    frame.select(frame.columns[::-1]).write_csv(source)
    keymix.seal(source, path, 3, keys, profile_path=spec, canaries=2, seed=324)
    placements = read_json(path.with_suffix('.placements.json'))
    assert len(placements) == 3
    found = set()
    for index, key in enumerate(keys.iterdir()):
        out = workdir / f'roster-{index}.csv'
        assert keymix.open_store(path, key.read_bytes(), out) == (32, True)
        fields = read_rows(out)[0]
        assert fields == frame.columns[::-1]
        hits = profile.check(pl.read_csv(out, infer_schema=False), get_hmac_key(), placements)
        assert len(hits) == 2
        placement, = {item['placement'] for item in hits}
        found.add(placement)
    assert found == set(placements)


def test_structure_detects_biased_positions_and_tags():
    balanced = [[(i * 3 + key, [], bytes((i % 16) * 16 + byte for byte in range(16)))
                 for i in range(160)] for key in range(3)]
    result = keymix._structure(balanced, 480)
    assert result['counts'] == [160, 160, 160]
    for field in ('position_uniform_p', 'tag_uniform_p'):
        assert result[field] == [1.0, 1.0, 1.0]
    balanced[0] = [(i, [], bytes(16)) for i in range(160)]
    result = keymix._structure(balanced, 480)
    assert result['position_between_keys_p'] < 0.001
    assert result['tag_between_keys_p'] < 0.001
