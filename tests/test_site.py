import json
from html.parser import HTMLParser
from io import StringIO
from pathlib import Path
from shutil import which
import subprocess

import polars as pl
import pytest

from mud.profiles import load_profile
from scripts.build_site_tables import site_tables


ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / 'site'
PROFILES = ROOT / 'configs/profiles'
REPOSITORY = 'https://github.com/project-mud-kr/project-mud'
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
       "img-src 'self' data:; base-uri 'none'; form-action 'none'")


def test_tables_match_distributions():
    source = json.loads((ROOT / 'configs/distributions.json').read_text(encoding='utf-8'))
    published = json.loads((SITE / 'tables.json').read_text(encoding='utf-8'))
    assert published == site_tables(source)
    assert 'jobs' not in published and 'domains' not in published


def test_site_profiles_match_sources():
    originals = {path.name: path.read_bytes() for path in PROFILES.glob('*.json')}
    copies = {path.name: path.read_bytes() for path in (SITE / 'profiles').glob('*.json')}
    assert originals and copies == originals


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []
        self.in_script = False

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        self.in_script = tag == 'script'

    def handle_endtag(self, tag):
        if tag == 'script':
            self.in_script = False

    def handle_data(self, data):
        if self.in_script:
            assert not data.strip()


def test_site_loads_only_local_assets_with_csp():
    page = Page()
    page.feed((SITE / 'index.html').read_text(encoding='utf-8'))
    assert [(tag, attrs['content']) for tag, attrs in page.tags
            if attrs.get('http-equiv', '').lower() == 'content-security-policy'] == [('meta', CSP)]
    urls = []
    for tag, attrs in page.tags:
        assert tag not in {'style', 'iframe', 'object', 'embed', 'base'}
        assert not any(name.startswith('on') or name in {'style', 'srcset', 'ping', 'formaction'}
                       for name in attrs)
        for name in ('href', 'src', 'action'):
            if name in attrs:
                urls.append((tag, name, attrs[name]))
    assert urls == [
        ('link', 'href', './style.css'),
        ('script', 'src', './app.js'),
        ('a', 'href', REPOSITORY + '/blob/main/docs/PROFILES.md'),
        ('a', 'href', '#terms-heading'),
        ('a', 'href', REPOSITORY),
    ]


def test_download_limit_and_terms():
    script = (SITE / 'app.js').read_text(encoding='utf-8')
    assert 'const MAX_ROWS = 1000;' in script
    assert '200000' not in script
    assert 'innerHTML' not in script
    assert 'localStorage' not in script

    html = (SITE / 'index.html').read_text(encoding='utf-8')
    assert '본인 소유이거나 동의받은 시스템에만 둡니다.' in html
    assert '전화·문자·메일·가입·로그인을 시도하지 않습니다.' in html
    assert '실제 유출 자료인 것처럼 퍼뜨리거나 팔지 않습니다.' in html
    page = Page()
    page.feed(html)
    inputs = {attrs['id']: attrs for tag, attrs in page.tags if tag == 'input'}
    assert inputs['consent']['type'] == 'checkbox' and 'checked' not in inputs['consent']
    assert inputs['rows']['value'] == '100' and inputs['rows']['max'] == '1000'
    for button in ('download-button', 'decoy-csv', 'ledger'):
        assert any(tag == 'button' and attrs.get('id') == button and 'disabled' in attrs
                   for tag, attrs in page.tags)


def test_sample_field_choices():
    page = Page()
    page.feed((SITE / 'index.html').read_text(encoding='utf-8'))
    start = next(i for i, (tag, attrs) in enumerate(page.tags)
                 if tag == 'select' and attrs.get('id') == 'sample-field')
    choices = page.tags[start + 1:start + 5]
    assert [(tag, attrs['value']) for tag, attrs in choices] == [
        ('option', 'personal'), ('option', 'semiconductor_etch'),
        ('option', 'plant_sensors'), ('option', 'battery_cell'),
    ]
    assert all(attrs.get('data-en') for _, attrs in choices)


def test_keymix_demo():
    page = Page()
    page.feed((SITE / 'index.html').read_text(encoding='utf-8'))
    ids = {attrs.get('id'): attrs for _, attrs in page.tags if 'id' in attrs}
    for number in (1, 2, 3):
        button = ids[f'keymix-{number}']
        assert button['data-en'] == f'Key {number}' and button['aria-pressed'] == 'false'
    assert 'disabled' in ids['keymix-answer'] and 'hidden' in ids['keymix-table']
    assert ids['keymix-answer']['data-en'] == 'Reveal answer'

    node = which('node')
    if node is None:
        pytest.skip('Node.js가 없어 웹 암호화 확인이 필요합니다.')
    script = r"""
import assert from 'node:assert/strict';
import {webcrypto} from 'node:crypto';
import {readFileSync} from 'node:fs';
globalThis.crypto ??= webcrypto;
globalThis.fetch = () => { throw new Error('키 체험은 네트워크를 사용하지 않습니다.'); };
const code = readFileSync('site/app.js').toString('base64');
const {makeKeymixDemo, makeGenerator} = await import('data:text/javascript;base64,' + code);
const tables = JSON.parse(readFileSync('site/tables.json', 'utf8'));
const demo = await makeKeymixDemo(makeGenerator(tables));
assert.equal(demo.records.length, 30);
assert.ok(demo.records.every(({tag}) => /^[0-9a-f]{32}$/.test(tag)));
const rosters = await Promise.all([0, 1, 2].map(key => demo.open(key)));
assert.deepEqual(rosters.map(rows => rows.length), [10, 10, 10]);
assert.equal(new Set(rosters.flat()).size, 30);
assert.ok(demo.answer >= 1 && demo.answer <= 3);
const selected = demo.records.find(record => rosters[0].includes(record.row));
selected.row[0] += ' 편집';
assert.equal((await demo.open(0)).length, 9);
assert.equal((await demo.open(1)).length, 10);
"""
    subprocess.run([node, '--input-type=module', '-e', script], cwd=ROOT, check=True, timeout=30)


def test_vault_demo_sections_and_translations():
    html = (SITE / 'index.html').read_text(encoding='utf-8')
    page = Page()
    page.feed(html)
    ids = {attrs['id']: (tag, attrs) for tag, attrs in page.tags if 'id' in attrs}
    assert list(ids).index('keymix-body') < list(ids).index('vault-heading') < list(ids).index('origin-heading')
    for name in ('heading', 'intro', 'next', 'ten', 'operator', 'reset', 'result-heading', 'limits', 'use'):
        assert ids[f'vault-{name}'][1]['data-en']
    for name in ('next', 'ten', 'operator', 'reset'):
        tag, attrs = ids[f'vault-{name}']
        assert tag == attrs['type'] == 'button'
    assert ids['vault-operator'][1]['aria-pressed'] == 'false'
    assert ids['vault-table'][1]['aria-live'] == 'polite'
    assert ids['vault-body'][0] == 'tbody'
    for name in ('operator-status', 'result-heading'):
        assert 'hidden' in ids[f'vault-{name}'][1]
    for text in ('침입자가 되어 보기', '다음 고객 조회', '10건 연달아 조회', '운영자 화면 보기', '처음부터 다시'):
        assert text in html
    script = (SITE / 'app.js').read_text(encoding='utf-8')
    assert "vaultReal: ['진짜', 'Real']" in script
    assert "vaultSynthetic: ['가짜(속임)', 'Fake (deception)']" in script
    assert "vaultMissing: ['없음', 'Not found']" in script
    for text in ('아직 경보가 울리지 않았습니다.', '내준 가짜', '얻은 진짜',
                 'No alarm yet.', 'Alarm on lookup', 'Fake records returned', 'Real records obtained'):
        assert text in script


def test_vault_demo_lookup_rules():
    node = which('node')
    if node is None:
        pytest.skip('Node.js가 없어 금고 체험의 조회 규칙을 확인할 수 없습니다.')
    script = r"""
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
globalThis.fetch = () => { throw new Error('금고 체험은 네트워크를 사용하지 않습니다.'); };
const code = readFileSync('site/app.js').toString('base64');
const {makeVaultDemo, lookupVault} = await import('data:text/javascript;base64,' + code);
const tables = JSON.parse(readFileSync('site/tables.json', 'utf8'));
const demo = makeVaultDemo(tables, 123);
const real = demo.records.flatMap(({genuine}, index) => genuine ? [index + 1] : []);
const bait = demo.records.findIndex(({genuine}) => !genuine) + 1;
assert.equal(demo.records.length, 60);
assert.equal(real.length, 20);

let alarmAt = 0;
for (const [count, number] of real.slice(0, 10).entries()) {
  const result = lookupVault(demo, number, count, alarmAt);
  assert.equal(result.kind, 'vaultReal');
  assert.deepEqual(result.row, demo.records[number - 1].row);
  assert.equal(result.alarmAt, 0);
}
assert.deepEqual(lookupVault(demo, real[10], 10, 0), {
  number: real[10], alarmAt: 11, kind: 'vaultMissing',
});
assert.equal(lookupVault(demo, real[10], 11, 11).kind, 'vaultSynthetic');

const missing = lookupVault(demo, bait, 0, 0);
assert.deepEqual(missing, {number: bait, alarmAt: 1, kind: 'vaultMissing'});
alarmAt = missing.alarmAt;
const existingEnds = new Set(demo.records.map(({row}) => row[2].slice(-4)));
for (const [index, {row: original}] of demo.records.entries()) {
  const number = index + 1;
  const result = lookupVault(demo, number, number, alarmAt);
  assert.equal(result.kind, 'vaultSynthetic');
  assert.equal(result.alarmAt, 1);
  assert.equal(result.row.length, 3);
  assert.notDeepEqual(result.row, original);
  assert.ok(!existingEnds.has(result.row[2].slice(-4)));
  assert.deepEqual(result, lookupVault(demo, number, number + 60, alarmAt));
}
"""
    result = subprocess.run([node, '--input-type=module', '-'], cwd=ROOT, input=script,
                            capture_output=True, encoding='utf-8', timeout=30)
    assert result.returncode == 0, result.stderr


def test_browser_samples_and_cli_decoy_compatibility():
    node = which('node')
    if node is None:
        pytest.skip('Node.js가 없어 브라우저 확인이 필요합니다.')
    script = r"""
import assert from 'node:assert/strict';
import {webcrypto} from 'node:crypto';
import {readFileSync, readdirSync} from 'node:fs';
globalThis.crypto ??= webcrypto;
const source = readFileSync('site/app.js').toString('base64');
const {generateProfileRows, generateRows, makeGenerator, makeProfileGenerator, plantProfileDecoys,
  recordsCsv, verifyOrigin} = await import('data:text/javascript;base64,' + source);
const readJson = path => JSON.parse(readFileSync(path, 'utf8'));
const tables = readJson('site/tables.json');
const personal = await generateRows(makeGenerator(tables), 200);
for (const [name, gender, birth, phone, email, region, district, masked, account, password] of personal) {
  assert.match(name, /^[가-힣]+$/);
  assert.ok(Object.hasOwn(tables.surnames, name.slice(0, -2)));
  assert.ok(Object.hasOwn(tables.genders, gender));
  assert.ok(birth < tables.as_of);
  assert.match(phone, /^010-[2-9]\d{3}-\d{4}$/);
  assert.ok(Object.hasOwn(tables.email_domains, email.split('@')[1]));
  assert.ok(tables.sigungu[region].includes(district));
  assert.match(masked, /^\d{6}-[1-4]\*{6}$/);
  assert.ok(Object.hasOwn(tables.account_groups, account.split('-').map(group => group.length).join('-')));
  assert.match(password, /^[a-zA-Z0-9!@#]{1,14}$/);
}
assert.deepEqual(await verifyOrigin(await recordsCsv(personal).text()), {matched: 200, total: 200, marked: true});

const result = {};
for (const file of readdirSync('site/profiles').filter(file => file.endsWith('.json'))) {
  const profile = readJson('site/profiles/' + file);
  let seed = 123;
  const make = makeProfileGenerator(profile, () => ((seed = (1664525 * seed + 1013904223) >>> 0) / 2 ** 32));
  const rows = generateProfileRows(make, 200);
  const {rows: mixed, ledger} = await plantProfileDecoys(rows, profile, make, 3, '시험 배치 "가"');
  const positions = mixed.flatMap((row, i) => row === rows[i] ? [] : [i + 1]);
  assert.equal(positions.length, 3);
  for (const batch of [rows, mixed]) {
    assert.equal(batch.length, 200);
    for (const [i, row] of batch.entries()) {
      const values = Object.fromEntries(profile.columns.map(({name}, j) => [name, row[j]]));
      for (const column of profile.columns) {
        const value = values[column.name];
        if (column.type === 'id') assert.equal(value, column.prefix + String(i + 1).padStart(8, '0'));
        if (column.type === 'category') assert.ok(column.values[value] > 0);
        if (column.type === 'timestamp') {
          const expected = Date.parse(column.start) + 1000 * column.interval_seconds * i;
          assert.ok(Math.abs(Date.parse(value) - expected) <= 1000 * column.jitter_seconds);
        }
        if ('decimals' in column) {
          const bounds = column.type === 'by_category' ? {...column, ...column.cases[values[column.source]]} : column;
          assert.ok(value >= bounds.min && value <= bounds.max, column.name);
          assert.equal(value, Number(value.toFixed(column.decimals)), column.name);
        }
        if (column.type === 'linear') {
          const predicted = Object.entries(column.weights).reduce((sum, [name, w]) => sum + values[name] * w,
            column.intercept ?? 0);
          const bounded = Math.min(Math.max(predicted, column.min), column.max);
          assert.ok(Math.abs(value - bounded) <= 5 * column.noise_std + 0.01, column.name);
        }
      }
    }
  }
  for (const [i, column] of profile.columns.entries()) {
    if (column.type !== 'drift') continue;
    const noNoise = makeProfileGenerator(profile, () => 0);
    const sequence = 100001;
    assert.equal(noNoise(sequence)[i], Number((column.start + (sequence - 1) * column.rate).toFixed(column.decimals)));
  }
  result[file] = {csv: await recordsCsv(mixed, profile).text(), ledger, positions};
}
console.log(JSON.stringify(result));
"""
    result = subprocess.run([node, '--input-type=module', '-'], cwd=ROOT, input=script,
                            capture_output=True, encoding='utf-8', timeout=30)
    assert result.returncode == 0, result.stderr
    for filename, sample in json.loads(result.stdout).items():
        profile = load_profile(PROFILES / filename)
        ledger = sample['ledger']
        frame = pl.read_csv(StringIO(sample['csv']), infer_schema=False)
        location = ledger['location']
        assert ledger['profile'] == profile.name
        assert profile.check(frame, ledger['key'].encode('utf-8'), [location]) == [
            {'row': row, 'placement': location} for row in sample['positions']
        ]
