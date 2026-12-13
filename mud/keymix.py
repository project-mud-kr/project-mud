"""키마다 다른 명단을 열 수 있는 CSV 묶음을 만든다."""

import argparse
from contextlib import ExitStack, contextmanager
import csv
from datetime import date
from decimal import Decimal
import hmac
import io
import json
import os
from pathlib import Path
import random
import re
import secrets
import sqlite3
from struct import Struct
from time import time_ns

from .lite import WORLD_ID_FULL


TAG = 'mud_tag'
KEY_SIZE = 32
PART = Struct('>16sII')
CONTACTS = ('phone', 'email', 'account')
RRN = re.compile(r'(?<![0-9])[0-9]{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])-?[0-9]{7}(?![0-9])')


def _key(path):
    with path.open('rb') as stream:
        value = stream.read(KEY_SIZE + 1)
    if len(value) != KEY_SIZE:
        raise ValueError('키 또는 조각 파일은 32바이트여야 합니다.')
    return value


def _private_fd(path):
    if os.name != 'nt':
        return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)

    # 윈도우에서는 상위 폴더의 권한을 물려받지 않고 파일 소유자만 읽고 쓴다.
    import ctypes as ct
    from ctypes import wintypes as wt
    import msvcrt

    class SecurityAttributes(ct.Structure):
        _fields_ = [('length', wt.DWORD), ('descriptor', ct.c_void_p), ('inherit', wt.BOOL)]

    kernel = ct.WinDLL('kernel32', use_last_error=True)
    convert = ct.WinDLL('advapi32', use_last_error=True).ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [wt.LPCWSTR, wt.DWORD, ct.POINTER(ct.c_void_p), ct.c_void_p]
    convert.restype = wt.BOOL
    create = kernel.CreateFileW
    create.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ct.POINTER(SecurityAttributes),
                       wt.DWORD, wt.DWORD, wt.HANDLE]
    create.restype = wt.HANDLE
    kernel.LocalFree.argtypes = [ct.c_void_p]
    kernel.LocalFree.restype = ct.c_void_p
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    descriptor = ct.c_void_p()
    if not convert('D:P(A;;GA;;;OW)', 1, ct.byref(descriptor), None):
        raise ct.WinError(ct.get_last_error())
    try:
        attributes = SecurityAttributes(ct.sizeof(SecurityAttributes), descriptor, False)
        handle = create(str(path.absolute()), 0x40000000, 0, ct.byref(attributes), 1, 0x80, None)
        if handle == ct.c_void_p(-1).value:
            raise ct.WinError(ct.get_last_error())
        try:
            return msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
        except OSError:
            kernel.CloseHandle(handle)
            path.unlink(missing_ok=True)
            raise
    finally:
        kernel.LocalFree(descriptor)


@contextmanager
def _outputs():
    # 새 파일만 만들고, 중간에 실패하면 이번 실행에서 만든 파일을 지운다.
    with ExitStack() as rollback:
        def create(path, *, private=False):
            if private:
                stream = os.fdopen(_private_fd(path), 'wb')
            else:
                stream = path.open('x', encoding='utf-8', newline='')
            rollback.callback(path.unlink, missing_ok=True)
            return stream

        yield create, rollback
        rollback.pop_all()


def _reader(stream):
    rows = csv.reader(stream, strict=True)
    fields = next(rows, [])
    if not fields or not all(fields) or len(set(fields)) != len(fields):
        raise ValueError('CSV의 열 이름이 비었거나 서로 겹칩니다.')
    return fields, rows


def _encoded(values):
    packed = bytearray()
    for value in values:
        data = value.encode('utf-8')
        packed.extend(len(data).to_bytes(4, 'big'))
        packed.extend(data)
    return packed


def _tag(key, payload):
    return hmac.digest(key, payload, 'sha256')[:16]


def _chain(key, previous, tag):
    return hmac.digest(key, previous + tag, 'sha256')


def _seal_path(store):
    return store.with_suffix('.seals.json')


def _check_rrn(fields, row):
    if any(RRN.search(value) for value in row):
        raise ValueError('완성된 주민등록번호 모양이 있는 자료는 저장할 수 없습니다.')
    if 'rrn_masked' in fields:
        identifier = row[fields.index('rrn_masked')]
        if re.fullmatch(r'[0-9]{6}-?[0-9]{7}', identifier):
            raise ValueError('주민등록번호의 뒷자리를 가린 자료를 사용하세요.')
        if re.fullmatch(WORLD_ID_FULL, identifier):
            raise ValueError('가상 식별번호의 뒷자리를 가린 자료를 사용하세요.')


def _frame_rows(frame, fields):
    return list(csv.reader(io.StringIO(frame.select(fields).write_csv(include_header=False)), strict=True))


def _formats(fields, real, profile):
    # 원본에서 값은 가져오지 않고 날짜와 숫자를 표에 적는 모양만 확인한다.
    formats = {}
    for index, name in enumerate(fields):
        if name in ('phone', 'account') and all(row[index].isascii() and row[index].isdigit() for row in real):
            formats[index] = lambda value: value.replace('-', '')
        elif name == 'birth_date':
            for pattern, form in ((r'\d{8}', '%Y%m%d'), (r'\d{4}/\d{2}/\d{2}', '%Y/%m/%d'),
                                  (r'\d{4}\.\d{2}\.\d{2}', '%Y.%m.%d')):
                if all(re.fullmatch(pattern, row[index]) for row in real):
                    formats[index] = lambda value, form=form: date.fromisoformat(value).strftime(form)
                    break
        elif profile is not None and (width := profile.columns[name].get('decimals')):
            if all(re.fullmatch(rf'-?\d+\.\d{{{width}}}', row[index]) for row in real):
                formats[index] = lambda value, width=width: f'{Decimal(value):.{width}f}'
    return formats


def _match_format(row, formats):
    for index, render in formats.items():
        row[index] = render(row[index])
    return row


def _contact_value(name, value):
    if name == 'email':
        return value.casefold()
    return re.sub('[^0-9]', '', value)


def _overlaps(row, excluded):
    return any(_contact_value(name, row[i]) in values for i, (name, values) in excluded.items())


def _synthetic(fields, real, key_count, rng, profile):
    from .generator import DISTRIBUTIONS, SCHEMA, sample_chunk
    from .storage import read_json

    if set(fields).difference(profile.columns if profile else SCHEMA):
        raise ValueError('지원하지 않는 칸이 있습니다. 생성기 또는 분야 틀의 열 이름을 사용하세요.')
    columns = {name: fields.index(name) for name in CONTACTS if name in fields}
    excluded = {i: (name, {_contact_value(name, row[i]) for row in real}) for name, i in columns.items()}
    style = 'marked' if any(
        name in fields and all(row[fields.index(name)].startswith(prefix) for row in real)
        for name, prefix in (('person_id', 'MUD-'), ('phone', 'TEST-'), ('account', 'TEST-ACCT-'))
    ) else 'realistic'
    tables = read_json(DISTRIBUTIONS) if profile is None else None
    start = len(real)

    def generate(count):
        nonlocal start
        seed = rng.getrandbits(64)
        frame = (sample_chunk(count, start, seed, tables, style=style) if profile is None
                 else profile.generate(count, seed))
        start += count
        return _frame_rows(frame, fields)

    groups = []
    for _ in range(key_count):
        accepted = []
        for _ in range(24):
            remaining = len(real) - len(accepted)
            if remaining <= 0:
                break
            size = remaining if not columns else remaining + max(remaining // 4, 16)
            accepted.extend(row for row in generate(size) if not _overlaps(row, excluded))
        if len(accepted) < len(real):
            raise ValueError('원본과 연락처가 겹치지 않는 합성 행을 충분히 만들지 못했습니다.')
        groups.append(accepted[:len(real)])
    return groups, style, excluded


def _revoke_batch(canary, path, placement):
    from .storage import read_json

    if not path.exists():
        return
    for record in read_json(path)['records']:
        existing = canary.lookup(record['email'])
        if existing and existing['placement'] == placement:
            canary.HoneytokenStore().revoke(existing['token_id'])
    path.with_name('placement.jsonl').unlink()
    path.unlink()
    path.parent.rmdir()


def _add_canaries(groups, fields, count, rng, profile, style, excluded, store, create, rollback):
    from . import canary
    from .honeytoken import get_hmac_key
    from .storage import read_json

    key = get_hmac_key()
    batch = secrets.token_hex(8)
    placements = [f'keymix-{batch}-{index}' for index in range(1, len(groups) + 1)]
    if profile is None and 'email' not in fields:
        raise ValueError('이메일로 미끼를 찾으려면 email 칸이 있어야 합니다.')
    if profile is not None and {profile.anchor, *profile.digits}.difference(fields):
        raise ValueError('분야 미끼를 찾는 데 필요한 열이 빠졌습니다.')

    for placement, group in zip(placements, groups):
        if profile is not None:
            frame = profile.generate(len(group), rng.getrandbits(64))
            additions = _frame_rows(profile.plant(frame, count, key, placement).tail(count), fields)
            if any(_overlaps(row, excluded) for row in additions):
                raise ValueError('분야 미끼의 연락처 값이 원본과 겹칩니다.')
        else:
            additions = []
            for _ in range(12):
                if len(additions) == count:
                    break
                # 발급된 주소만 기존 감지 대장으로 대조하고 실제 값은 재사용하지 않는다.
                path = canary.make_set(placement, count - len(additions), rng.getrandbits(64),
                                       notice=False, style=style)
                rollback.callback(_revoke_batch, canary, path, placement)
                records = read_json(path)['records']
                rows = [[str(record[name]) for name in fields] for record in records]
                if any(_overlaps(row, excluded) for row in rows):
                    _revoke_batch(canary, path, placement)
                    continue
                additions.extend(rows)
            if len(additions) != count:
                raise ValueError('원본과 값이 겹치지 않는 이메일 미끼를 충분히 만들지 못했습니다.')
        group.extend(additions)
    if profile is not None:
        with create(store.with_suffix('.placements.json')) as stream:
            json.dump(placements, stream)
            stream.write('\n')


def seal(real, store, key_count, key_dir, *, real_key_file=None, profile_path=None, canaries=0, seed=None):
    if key_count < 2 or canaries < 0 or seed is not None and seed < 0:
        raise ValueError('키는 2개 이상, 미끼 행 수와 시드는 0 이상으로 입력하세요.')
    with real.open(encoding='utf-8-sig', newline='') as stream:
        fields, reader = _reader(stream)
        original = list(reader)
    if not original or any(len(row) != len(fields) for row in original):
        raise ValueError('행이 하나 이상 필요하고 각 행의 칸 수는 머리글과 같아야 합니다.')
    if TAG in fields or any(RRN.search(name) for name in fields):
        raise ValueError('원본 표의 열 이름을 확인하세요.')
    for row in original:
        _check_rrn(fields, row)

    profile = None
    if profile_path is not None:
        from .profiles import load_profile

        profile = load_profile(profile_path)

    rng = random.Random(seed)
    shuffle = secrets.SystemRandom().shuffle
    real_key = _key(real_key_file) if real_key_file is not None else secrets.token_bytes(KEY_SIZE)
    keys = [real_key]
    while len(keys) < key_count:
        candidate = secrets.token_bytes(KEY_SIZE)
        if candidate not in keys:
            keys.append(candidate)
    shuffle(keys)
    real_index = keys.index(real_key)
    names = set()
    while len(names) < key_count:
        names.add(f'key-{secrets.token_hex(4)}.key')
    paths = [key_dir / name for name in sorted(names)]
    groups, style, excluded = _synthetic(fields, original, key_count - 1, rng, profile)
    formats = _formats(fields, original, profile)
    for group in groups:
        for row in group:
            _match_format(row, formats)
    groups.insert(real_index, original)

    with _outputs() as (create, rollback):
        # 빈 파일을 먼저 확보해 기존 결과와 동시에 실행하는 작업을 보호한다.
        with create(store) as table, create(_seal_path(store)) as sidecar:
            if canaries:
                sizes = [len(group) for group in groups]
                _add_canaries(groups, fields, canaries, rng, profile, style, excluded, store, create, rollback)
                for size, group in zip(sizes, groups):
                    for row in group[size:]:
                        _match_format(row, formats)
            rows = [(index, row) for index, group in enumerate(groups) for row in group]
            shuffle(rows)
            chains = [hmac.digest(key, b'seal', 'sha256') for key in keys]
            prefix = _encoded(fields)
            writer = csv.writer(table, lineterminator='\n', quoting=csv.QUOTE_ALL)
            writer.writerow([*fields, TAG])
            for index, row in rows:
                _check_rrn(fields, row)
                tag = _tag(keys[index], prefix + _encoded(row))
                chains[index] = _chain(keys[index], chains[index], tag)
                writer.writerow([*row, tag.hex()])
            seals = [value.hex() for value in chains]
            shuffle(seals)
            json.dump(seals, sidecar)
            sidecar.write('\n')

        key_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        for path, key in zip(paths, keys):
            with create(path, private=True) as stream:
                stream.write(key)
        stamp = time_ns()
        for path in paths:
            os.utime(path, ns=(stamp, stamp))
    return paths[real_index]


def inspect(store, key, on_header=None, on_match=None):
    """일치한 건수와 봉인 결과를 돌려준다. 표식이 맞는 행만 전달한다."""
    seals = json.loads(_seal_path(store).read_text(encoding='utf-8'))
    if not isinstance(seals, list) or len(seals) < 2 or not all(
        isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) for value in seals
    ):
        raise ValueError('봉인 곁 파일의 형식을 확인하세요.')
    chain = hmac.digest(key, b'seal', 'sha256')
    count = 0
    with store.open(encoding='utf-8-sig', newline='') as stream:
        header, records = _reader(stream)
        if len(header) < 2 or header[-1] != TAG:
            raise ValueError('CSV에서 mud_tag 열을 찾을 수 없습니다.')
        fields = header[:-1]
        prefix = _encoded(fields)
        if on_header is not None:
            on_header(fields)
        for position, row in enumerate(records):
            if len(row) != len(header) or not re.fullmatch('[0-9a-f]{32}', row[-1]):
                continue
            tag = _tag(key, prefix + _encoded(row[:-1]))
            if hmac.compare_digest(tag, bytes.fromhex(row[-1])):
                count += 1
                chain = _chain(key, chain, tag)
                if on_match is not None:
                    on_match(position, row[:-1], tag)
    matches = [hmac.compare_digest(chain.hex(), value) for value in seals]
    return count, any(matches)


def open_store(store, key, out):
    with _outputs() as (create, _):
        with create(out) as stream:
            writer = csv.writer(stream, lineterminator='\n', quoting=csv.QUOTE_ALL)
            return inspect(store, key, writer.writerow, lambda _, row, tag: writer.writerow(row))


def _xor(left, right):
    return bytes(a ^ b for a, b in zip(left, right, strict=True))


def split(key_file, parts, out_dir):
    if not 2 <= parts < 2**32:
        raise ValueError('조각 수는 2개 이상이고 2의 32제곱보다 작아야 합니다.')
    remainder = _key(key_file)
    group = secrets.token_bytes(16)
    out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    # 복원에는 조각이 모두 필요하다. 일부 조각만 쓰는 방법은 다음 과제다.
    with _outputs() as (create, _):
        for index in range(1, parts + 1):
            share = remainder if index == parts else secrets.token_bytes(KEY_SIZE)
            with create(out_dir / f'part-{index}.key', private=True) as stream:
                stream.write(PART.pack(group, parts, index))
                stream.write(share)
            remainder = _xor(remainder, share)


def join(parts, out):
    if len(parts) < 2:
        raise ValueError('조각 파일을 2개 이상 지정하세요.')
    groups, indexes = set(), set()
    value = bytes(KEY_SIZE)
    for path in parts:
        with path.open('rb') as stream:
            chunk = stream.read(PART.size + KEY_SIZE + 1)
        if len(chunk) != PART.size + KEY_SIZE:
            raise ValueError('조각 파일의 크기가 잘못되었습니다.')
        group, count, index = PART.unpack_from(chunk)
        if count != len(parts) or not 1 <= index <= count:
            raise ValueError('같은 묶음의 조각을 모두 지정하세요.')
        groups.add(group)
        indexes.add(index)
        value = _xor(value, chunk[PART.size:])
    if len(groups) != 1 or len(indexes) != len(parts):
        raise ValueError('같은 묶음의 서로 다른 조각을 모두 지정하세요.')
    with _outputs() as (create, _):
        with create(out, private=True) as stream:
            stream.write(value)


def _structure(picks, total):
    from scipy.stats import chi2_contingency, chisquare

    positions = [[0] * 10 for _ in picks]
    tags = [[0] * 256 for _ in picks]
    for selected, bins, byte_counts in zip(picks, positions, tags):
        for position, _, tag in selected:
            bins[position * len(bins) // total] += 1
            for byte in tag:
                byte_counts[byte] += 1
    return {
        'counts': [len(selected) for selected in picks],
        'position_uniform_p': [float(chisquare(bins).pvalue) for bins in positions],
        'tag_uniform_p': [float(chisquare(bins).pvalue) for bins in tags],
        'position_between_keys_p': float(chi2_contingency(positions).pvalue),
        'tag_between_keys_p': float(chi2_contingency(tags).pvalue),
    }


def _content_auc(fields, original, synthetic):
    import numpy as np
    import polars as pl
    from sklearn.compose import ColumnTransformer
    from sklearn.linear_model import LogisticRegression
    from sklearn.model_selection import StratifiedKFold, cross_val_score
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import OneHotEncoder, StandardScaler

    from .distinguish import CATEGORICAL, NUMERIC, STRING_CATEGORICAL, STRING_NUMERIC, _string_features

    frames = pl.from_dicts([dict(zip(fields, row)) for pick in (original, synthetic) for _, row, _ in pick])
    frames = _string_features(frames.with_columns(pl.col('birth_date').str.to_date()))
    numeric = [name for name in NUMERIC + STRING_NUMERIC if name in frames.columns]
    categorical = [name for name in CATEGORICAL + STRING_CATEGORICAL if name in frames.columns]
    matrix = frames.select([*numeric, *categorical]).to_numpy()
    labels = np.repeat([0, 1], [len(original), len(synthetic)])
    transform = ColumnTransformer([
        ('numeric', StandardScaler(), list(range(len(numeric)))),
        ('category', OneHotEncoder(handle_unknown='ignore'), list(range(len(numeric), matrix.shape[1]))),
    ])
    model = make_pipeline(transform, LogisticRegression(max_iter=500))
    folds = StratifiedKFold(n_splits=5, shuffle=True, random_state=141)
    return float(cross_val_score(model, matrix, labels, cv=folds, scoring='roc_auc', error_score='raise').mean())


def selftest():
    from .generator import DISTRIBUTIONS, sample_chunk
    from .storage import DATA, read_json

    DATA.mkdir(exist_ok=True)
    base = DATA / f'keymix-test-{secrets.token_hex(8)}'
    base.mkdir()
    source, store, keys = base / 'input.csv', base / 'store.csv', base / 'keys'
    try:
        frame = sample_chunk(1000, 0, 141, read_json(DISTRIBUTIONS))
        frame.write_csv(source)
        real = seal(source, store, 3, keys, seed=141)
        rosters = []
        for path in [real, *sorted(path for path in keys.iterdir() if path != real)]:
            selected = []
            count, valid = inspect(store, _key(path), on_match=lambda *row: selected.append(row))
            if not valid or count != frame.height:
                raise ValueError('구분 시험에서 명단 건수 또는 봉인이 맞지 않습니다.')
            rosters.append(selected)
        result = _structure(rosters, frame.height * len(rosters))
        result['synthetic_auc'] = [_content_auc(frame.columns, rosters[0], roster) for roster in rosters[1:]]
        return result
    finally:
        if keys.is_dir():
            for path in keys.glob('key-*.key'):
                path.unlink()
            keys.rmdir()
        for path in (source, store, _seal_path(store)):
            path.unlink(missing_ok=True)
        base.rmdir()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    seal_cmd = commands.add_parser('seal', help='키와 CSV 묶음을 만듭니다.')
    for option in ('--real', '--out', '--key-dir'):
        seal_cmd.add_argument(option, type=Path, required=True)
    seal_cmd.add_argument('--keys', type=int, required=True)
    seal_cmd.add_argument('--real-key-file', type=Path)
    seal_cmd.add_argument('--profile', type=Path)
    seal_cmd.add_argument('--canaries', type=int, default=0)
    seal_cmd.add_argument('--seed', type=int)
    open_cmd = commands.add_parser('open', help='지정한 키의 명단을 열고 봉인을 확인합니다.')
    verify_cmd = commands.add_parser('verify', help='지정한 키의 봉인을 확인합니다.')
    for command in (open_cmd, verify_cmd):
        command.add_argument('--store', type=Path, required=True)
        command.add_argument('--key-file', type=Path, required=True)
    open_cmd.add_argument('--out', type=Path, required=True)
    split_cmd = commands.add_parser('split', help='키를 조각으로 나눕니다.')
    split_cmd.add_argument('--key-file', type=Path, required=True)
    split_cmd.add_argument('--parts', type=int, required=True)
    split_cmd.add_argument('--out-dir', type=Path, required=True)
    join_cmd = commands.add_parser('join', help='조각을 모두 모아 키를 복원합니다.')
    join_cmd.add_argument('--parts', nargs='+', type=Path, required=True)
    join_cmd.add_argument('--out', type=Path, required=True)
    commands.add_parser('selftest', help='합성 명단을 얼마나 구별할 수 있는지 측정합니다.')
    args = parser.parse_args(argv)

    from .honeytoken import MissingHmacKey

    try:
        match args.command:
            case 'seal':
                real = seal(args.real, args.out, args.keys, args.key_dir, real_key_file=args.real_key_file,
                            profile_path=args.profile, canaries=args.canaries, seed=args.seed)
                print(f'진짜 키 파일은 {real.name}입니다.')
            case 'open' | 'verify':
                key = _key(args.key_file)
                count, valid = (open_store(args.store, key, args.out) if args.command == 'open'
                                else inspect(args.store, key))
                if not valid and not count:
                    print('이 묶음의 키가 아님. 봉인 안 맞음.')
                    return 1
                print('봉인 맞음.' if valid else '봉인 안 맞음.')
                return int(not valid)
            case 'split':
                split(args.key_file, args.parts, args.out_dir)
            case 'join':
                join(args.parts, args.out)
            case 'selftest':
                print(json.dumps(selftest(), ensure_ascii=False, indent=2))
    except (OSError, sqlite3.Error, UnicodeError, csv.Error, json.JSONDecodeError):
        parser.exit(2, '파일 또는 대장을 읽거나 저장할 수 없습니다. 형식, 권한, 기존 파일을 확인하세요.\n')
    except (ValueError, MissingHmacKey) as error:
        parser.exit(2, f'{error}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
