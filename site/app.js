const MAX_ROWS = 1000;
const SAMPLE_ROWS = 20;
const DECOY_COUNT = 3;
const HASH_BATCH = 256;
const MUD_WEB_MARK = 'MUD_WEB_MARK';
const COLUMNS = ['name', 'gender', 'birth_date', 'phone', 'email', 'sido', 'sigungu',
  'rrn_masked', 'account', 'password'];
const NAME = 0;
const BIRTH = 2;
const PHONE = 3;
const EMAIL = 4;
const ACCOUNT = 8;
const DAY = 86400000;
const encoder = new TextEncoder();
const decimal = (number, width) => String(number).padStart(width, '0');
const integer = (size, random = Math.random) => Math.floor(random() * size);
const pick = (values, random) => values[integer(values.length, random)];

function weighted(table, transform = value => value) {
  let total = 0;
  const entries = Object.entries(table).map(([value, weight]) => ({
    value: transform(value), limit: total += weight,
  }));
  return (random = Math.random) => {
    const point = random() * total;
    return entries.find(entry => point < entry.limit).value;
  };
}

function birthPicker(asOf, bands) {
  const [year, month, day] = asOf.split('-').map(Number);
  const cutoff = age => Date.UTC(year - age, month - 1,
    Math.min(day, new Date(Date.UTC(year - age, month, 0)).getUTCDate()));
  const birthBand = weighted(bands, band => {
    const [low, high] = band.split('-').map(Number);
    const bounds = [];
    for (let age = low; age <= high; age++) {
      const first = cutoff(age + 1) + DAY;
      bounds.push([first, 1 + (cutoff(age) - first) / DAY]);
    }
    return bounds;
  });
  return random => {
    const [first, days] = pick(birthBand(random), random);
    return new Date(first + integer(days, random) * DAY).toISOString().slice(0, 10);
  };
}

function dubeolsik(word) {
  const initials = 'r R s e E f a q Q t T d w W c z x v g'.split(' ');
  const vowels = 'k o i O j p u P h hk ho hl y n nj np nl b m ml l'.split(' ');
  const finals = ' r R rt s sw sg e f fr fa fq ft fx fv fg a q qt t T d w c z x v g'
    .split(' ');
  return Array.from(word, syllable => {
    const code = syllable.charCodeAt(0) - 0xac00;
    return initials[Math.floor(code / 588)] + vowels[Math.floor(code / 28) % 21] + finals[code % 28];
  }).join('');
}

export function makeGenerator(tables) {
  const surname = weighted(tables.surnames);
  const first = weighted(tables.first_syllables);
  const last = weighted(tables.last_syllables);
  const gender = weighted(tables.genders);
  const region = weighted(tables.sido);
  const domain = weighted(tables.email_domains);
  const birth = birthPicker(tables.as_of, tables.age_bands);
  const passwordPattern = weighted(tables.password_patterns);
  const koreanWord = weighted(tables.password_words_ko, dubeolsik);
  const englishWord = weighted(tables.password_words_en);
  const accountWidths = weighted(tables.account_groups, group => {
    const widths = group.split('-').map(Number);
    if (widths.length < 2 || widths.length > 4
        || widths.some(width => !Number.isInteger(width) || width < 1 || width > 6)
        || widths.at(-1) < 3 || [13, 16].includes(widths.reduce((sum, width) => sum + width, 0))) {
      throw new Error('tablesError');
    }
    return widths;
  });

  function password(stem, year, mmdd, yymmdd, phoneEnd) {
    const digits = pick(['12', '23', '00', '123', '111', '007', '1234', '0000', '1111', '1004']);
    let value;
    switch (passwordPattern()) {
      case 'korean':
        value = koreanWord() + digits;
        break;
      case 'email_birth':
        if (stem.length <= 12 && !/test|mud/i.test(stem)) {
          const suffixes = stem.length > 10 ? [year.slice(2)] : [year.slice(2), mmdd, year];
          value = stem + pick(suffixes);
        }
        break;
      case 'phone_or_birth':
        value = pick([yymmdd, 'go' + phoneEnd, 'my' + yymmdd]);
        break;
    }
    value ??= englishWord() + digits;
    if (Math.random() < tables.password_variations.uppercase_rate) {
      value = value[0].toUpperCase() + value.slice(1);
    }
    if (value.length < 14 && Math.random() < tables.password_variations.suffix_rate) {
      value += pick('!@#');
    }
    return value;
  }

  return async signature => {
    // 이름에 맞는 이메일과 전화 끝자리만 HMAC 바이트에서 고른다.
    let random = Math.random;
    if (signature) {
      const bytes = new DataView(signature);
      let offset = 0;
      random = () => {
        const value = bytes.getUint16(offset);
        offset += 2;
        return value / 65536;
      };
    }
    const family = surname(random);
    const givenFirst = first(random);
    const givenLast = last(random);
    const familyLatin = tables.surname_romanization[family];
    const givenLatin = tables.given_romanization[givenFirst] + tables.given_romanization[givenLast];
    const birthday = birth(random);
    const [year, month, day] = birthday.split('-');
    const mmdd = month + day;
    const yymmdd = year.slice(2) + mmdd;
    const stem = pick([familyLatin + '.' + givenLatin, givenLatin + '_' + familyLatin,
      familyLatin + givenLatin], random);
    const suffix = pick([year.slice(2), year, '.' + mmdd, decimal(integer(1000, random), 3), ''], random);
    const phoneEnd = decimal(integer(10000, random), 4);
    const email = stem + suffix + '@' + domain();
    const phone = '010-' + (2000 + integer(8000)) + '-' + phoneEnd;
    const sex = gender();
    const sido = region();
    const sigungu = pick(tables.sigungu[sido]);
    const masked = yymmdd + '-' + ((Number(year) < 2000 ? 1 : 3) + Number(sex === '여')) + '******';
    const account = accountWidths().map(width => decimal(integer(10 ** width), width)).join('-');
    const name = family + givenFirst + givenLast;
    const mark = await accountMark(name, birthday, phone);
    return [name, sex, birthday, phone, email, sido, sigungu, masked, account.slice(0, -3) + mark,
      password(stem.replace(/[._]/g, ''), year, mmdd, yymmdd, phoneEnd)];
  };
}

export async function generateRows(makeRow, count) {
  if (!Number.isInteger(count) || count < 1 || count > MAX_ROWS) throw new Error('invalidRows');
  return Promise.all(Array.from({length: count}, () => makeRow()));
}

function csvValue(value) {
  if (/^[\s\uFEFF]*[=+\-@]/.test(value)) throw new Error('unsafeCsv');
  return /[",\r\n]/.test(value) ? '"' + value.replaceAll('"', '""') + '"' : value;
}

export function recordsCsv(rows) {
  const lines = [COLUMNS.join(','), ...rows.map(row => row.map(csvValue).join(','))];
  return new Blob(['\uFEFF', lines.join('\r\n'), '\r\n'], {type: 'text/csv;charset=utf-8'});
}

const hex = bytes => Array.from(new Uint8Array(bytes), byte => byte.toString(16).padStart(2, '0')).join('');
const sha256 = value => crypto.subtle.digest('SHA-256', encoder.encode(value));
const hashHex = async value => hex(await sha256(value));

// 공개 상수와 세 칸을 JSON 배열로 묶고 UTF-8로 해시한다.
// SHA-256의 앞 4바이트를 큰 자리부터 읽고, 1000으로 나눈 나머지를 쓴다.
// 무작위 끝자리가 우연히 맞을 확률은 1/1000이다. 서로 다른 행을 함께 보면 판정이 더 확실해진다.
export async function accountMark(name, birth, phone) {
  const digest = await sha256(JSON.stringify([MUD_WEB_MARK, name, birth, phone]));
  return decimal(new DataView(digest).getUint32(0) % 1000, 3);
}

const emailValue = value => value.toLowerCase();
const phoneValue = value => value.replace(/\D/g, '');
const domainLabel = '[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?';
const domainPattern = '(?:' + domainLabel + '\\.)+' + domainLabel;

export async function plantDecoys(rows, makeRow, count, location) {
  location = location.trim();
  if (!location || location.length > 120) throw new Error('invalidLocation');
  if (!Number.isInteger(count) || count < 1 || count > rows.length) throw new Error('invalidDecoys');

  const key = crypto.getRandomValues(new Uint8Array(32));
  const hmacKey = await crypto.subtle.importKey('raw', key, {name: 'HMAC', hash: 'SHA-256'}, false, ['sign']);
  const usedEmails = new Set(rows.map(row => emailValue(row[EMAIL])));
  const usedPhones = new Set(rows.map(row => phoneValue(row[PHONE])));
  const positions = rows.map((_, index) => index);
  const planted = rows.slice();
  const markers = [];
  // 이메일이나 전화가 겹치면 다음 번호로 다시 뽑는다.
  for (let next = 0; markers.length < count; next++) {
    if (next >= count * 20 + 1024) throw new Error('markerError');
    const signature = await crypto.subtle.sign('HMAC', hmacKey,
      encoder.encode(JSON.stringify([location, next])));
    const row = await makeRow(signature);
    const email = emailValue(row[EMAIL]);
    const phone = phoneValue(row[PHONE]);
    if (usedEmails.has(email) || usedPhones.has(phone)) continue;
    usedEmails.add(email);
    usedPhones.add(phone);
    const index = integer(positions.length);
    planted[positions.splice(index, 1)[0]] = row;
    const [emailHash, phoneHash] = await Promise.all([hashHex(email), hashHex(phone)]);
    markers.push({email: emailHash, phone: phoneHash});
  }
  return {rows: planted, ledger: {key: hex(key), location, markers}};
}

// 따옴표 안의 쉼표, 줄바꿈, 겹따옴표를 처리한다.
export function* csvRows(csv) {
  let start = csv.charCodeAt(0) === 0xfeff ? 1 : 0;
  if (start === csv.length) throw new Error('invalidCsv');
  const delimiter = /[",\r\n]/g;
  let row = [];
  while (start < csv.length) {
    let value;
    if (csv[start] === '"') {
      let end = csv.indexOf('"', start + 1);
      while (end !== -1 && csv[end + 1] === '"') end = csv.indexOf('"', end + 2);
      if (end === -1) throw new Error('invalidCsv');
      value = csv.slice(start + 1, end).replaceAll('""', '"');
      start = end + 1;
    } else {
      delimiter.lastIndex = start;
      const next = delimiter.exec(csv);
      const end = next ? next.index : csv.length;
      value = csv.slice(start, end);
      start = end;
    }
    const separator = csv[start];
    if (separator && separator !== ',' && separator !== '\n' && separator !== '\r') {
      throw new Error('invalidCsv');
    }
    row.push(value);
    if (separator !== ',') {
      yield row;
      row = [];
    }
    start += separator === '\r' && csv[start + 1] === '\n' ? 2 : 1;
  }
  if (row.length) yield [...row, ''];
}

export async function verifyOrigin(csv) {
  const rows = csvRows(csv);
  const columns = rows.next().value;
  const names = [COLUMNS[NAME], COLUMNS[BIRTH], COLUMNS[PHONE], COLUMNS[ACCOUNT]];
  const indices = names.map(name => columns.indexOf(name));
  if (indices.some((index, i) => index < 0 || index !== columns.lastIndexOf(names[i]))) {
    throw new Error('originColumns');
  }

  let total = 0;
  let matched = 0;
  const distinctRows = new Set();
  const distinctMatches = new Set();
  for (const row of rows) {
    if (row.length === 1 && row[0] === '') continue;
    if (row.length !== columns.length) throw new Error('invalidCsv');
    total++;
    const [name, birth, phone, account] = indices.map(index => row[index]);
    const identity = JSON.stringify([name, birth, phone]);
    distinctRows.add(identity);
    if (name && birth && phone && /^\d+(?:-\d+)*-\d{3,}$/.test(account)
        && account.endsWith(await accountMark(name, birth, phone))) {
      matched++;
      distinctMatches.add(identity);
    }
  }
  if (!total) throw new Error('invalidCsv');
  // 같은 행을 복사해도 판정에 필요한 서로 다른 행 수가 늘어나지 않는다.
  const marked = distinctRows.size >= 20 && matched * 10 > total * 9
    && distinctMatches.size * 10 > distinctRows.size * 9;
  return {matched, total, marked};
}

function readLedger(text) {
  let ledger;
  try {
    ledger = JSON.parse(text);
  } catch {
    throw new Error('invalidLedger');
  }
  const hash = value => typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);
  if (!hash(ledger?.key) || typeof ledger.location !== 'string' || !ledger.location.trim()
      || ledger.location.length > 120 || !Array.isArray(ledger.markers) || !ledger.markers.length
      || ledger.markers.some(marker => !hash(marker?.email) || !hash(marker?.phone))) {
    throw new Error('invalidLedger');
  }
  return ledger;
}

export async function compareCsv(ledgerText, csv) {
  const {location, markers} = readLedger(ledgerText);
  const emails = new Map();
  const phones = new Map();
  for (let index = 0; index < markers.length; index++) {
    const {email, phone} = markers[index];
    if (emails.has(email) || phones.has(phone)) throw new Error('invalidLedger');
    emails.set(email, index);
    phones.set(phone, index);
  }

  const emailPattern = new RegExp('(?<![a-z0-9._%+-])[a-z0-9._%+-]{1,64}@'
    + domainPattern + '(?![a-z0-9-])', 'gi');
  const phonePattern = /(?<!\d)010[ \t).-]*\d{4}[ \t.-]*\d{4}(?!\d)/g;
  const matched = new Set();
  const batch = new Map();
  async function checkBatch() {
    await Promise.all(Array.from(batch, async ([value, hashes]) => {
      const match = hashes.get(await hashHex(value));
      if (match !== undefined) matched.add(match);
    }));
    batch.clear();
  }

  for (const row of csvRows(csv)) {
    for (const value of row) {
      for (const [pattern, normalize, hashes] of [
        [emailPattern, emailValue, emails], [phonePattern, phoneValue, phones],
      ]) {
        for (const [found] of value.matchAll(pattern)) {
          batch.set(normalize(found), hashes);
          if (batch.size >= HASH_BATCH) await checkBatch();
        }
      }
    }
  }
  await checkBatch();
  return {location, matched: matched.size, total: markers.length};
}

const messages = {
  preparing: ['샘플을 만드는 중입니다.', 'Preparing the sample…'],
  downloading: ['CSV를 만드는 중입니다.', 'Preparing the CSV…'],
  downloaded: ['CSV 내려받기를 시작했습니다.', 'CSV download started.'],
  planting: ['미끼를 섞는 중입니다.', 'Mixing in decoys…'],
  planted: ['샘플에 미끼 3건을 섞었습니다.', 'Three decoys were mixed into the sample.'],
  answer: [
    positions => '미끼가 있는 행은 ' + positions + '번입니다.',
    positions => 'Decoys are in rows ' + positions + '.',
  ],
  comparing: ['파일을 대조하는 중입니다.', 'Checking files…'],
  compared: [
    (location, matched, total) => '보관 위치 ' + location + ' · 미끼 ' + total + '건 중 ' + matched + '건 일치',
    (location, matched, total) => location + ' · ' + matched + ' of ' + total + ' decoys matched',
  ],
  originMarked: [
    (matched, total) => total + '건 중 ' + matched + '건 일치. 이 도구로 만든 자료로 판정합니다. 무작위로 일치할 가능성은 사실상 0입니다.',
    (matched, total) => matched + ' of ' + total + ' rows match. This appears to be data from this tool. Chance agreement is effectively zero.',
  ],
  originUnclear: [
    (matched, total) => total + '건 중 ' + matched + '건 일치. 우연히 일치했을 가능성을 배제하기 어려워 출처를 판정할 수 없습니다.',
    (matched, total) => matched + ' of ' + total + ' rows match. The source is undetermined because chance agreement cannot be ruled out.',
  ],
  tablesError: ['분포표를 읽을 수 없습니다. 잠시 후 다시 시도하세요.', 'Could not load the tables. Try again shortly.'],
  invalidRows: ['건수는 1~1,000 사이의 정수로 입력하세요.', 'Enter a whole number from 1 to 1,000.'],
  invalidLocation: ['보관 위치 이름을 입력하세요.', 'Enter a storage location name.'],
  invalidDecoys: ['샘플보다 미끼가 많습니다.', 'There are more decoys than sample rows.'],
  markerError: ['서로 다른 미끼를 만들지 못했습니다. 다시 시도하세요.', 'Could not make distinct decoys. Try again.'],
  invalidLedger: ['이 도구에서 받은 미끼 대장 JSON을 고르세요.', 'Choose a decoy ledger JSON from this tool.'],
  invalidCsv: ['UTF-8로 저장한 쉼표 구분 CSV를 고르세요.', 'Choose a comma-separated CSV saved as UTF-8.'],
  originColumns: ['CSV에 name, birth_date, phone, account 열이 각각 하나씩 있어야 합니다.', 'The CSV needs one each of the name, birth_date, phone and account columns.'],
  fileError: ['파일을 읽을 수 없습니다. 다시 선택하세요.', 'Could not read the file. Choose it again.'],
  cryptoError: ['이 도구를 사용하려면 HTTPS 또는 localhost에서 여세요.', 'Open this tool over HTTPS or localhost.'],
  unsafeCsv: ['CSV에 쓸 수 없는 값이 생겼습니다. 다시 만들어 보세요.', 'A record contained an unsafe CSV value. Try generating again.'],
  unexpected: ['작업을 끝내지 못했습니다. 다시 시도하세요.', 'Could not complete the operation. Try again.'],
};

async function readFile(file) {
  try {
    return await file.text();
  } catch {
    throw new Error('fileError');
  }
}

function saveFile(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function startPage() {
  const element = id => document.getElementById(id);
  const language = element('language');
  const consent = element('consent');
  const sampleBody = element('sample-body');
  const originFile = element('origin-file');
  const ledgerFile = element('ledger-file');
  const csvFile = element('csv-file');
  const translated = Array.from(document.querySelectorAll('[data-en]'), node => [node, node.textContent]);
  const statuses = new Map();
  let english = false;
  let makeRow;
  let baseRows = [];
  let planted;
  let busy = false;

  function setStatus(section, key, ...args) {
    statuses.set(section, [key, ...args]);
    const message = key ? messages[key][Number(english)] : '';
    const numbers = new Intl.NumberFormat(english ? 'en' : 'ko');
    element(section + '-status').textContent = typeof message === 'function'
      ? message(...args.map(arg => typeof arg === 'number' ? numbers.format(arg) : arg))
      : message;
  }

  language.addEventListener('click', () => {
    english = !english;
    document.documentElement.lang = english ? 'en' : 'ko';
    document.title = english ? 'Browser tool · Project MUD' : '브라우저 도구 · Project MUD';
    language.lang = english ? 'ko' : 'en';
    language.textContent = english ? '한국어' : 'English';
    for (const [node, korean] of translated) node.textContent = english ? node.dataset.en : korean;
    for (const [section, status] of statuses) setStatus(section, ...status);
  });

  function updateControls() {
    element('sample-button').disabled = busy;
    element('download-button').disabled = busy || !baseRows.length || !consent.checked;
    element('plant-button').disabled = busy || !baseRows.length;
    element('answer-button').disabled = busy || !planted;
    element('decoy-csv').disabled = element('ledger').disabled = busy || !planted || !consent.checked;
    element('compare-button').disabled = busy;
    originFile.disabled = ledgerFile.disabled = csvFile.disabled = busy;
  }

  function renderSample(rows) {
    sampleBody.replaceChildren(...rows.map((row, index) => {
      const tr = document.createElement('tr');
      const number = document.createElement('th');
      number.scope = 'row';
      number.textContent = index + 1;
      tr.append(number);
      // 화면에는 전화 가운데 자리와 이메일 아이디 일부를 가린다. 우연히 실제 번호·주소와 같을 수 있어서다.
      row.forEach((value, column) => {
        const cell = document.createElement('td');
        if (COLUMNS[column] === 'phone') value = value.replace(/-\d+-/, '-****-');
        if (COLUMNS[column] === 'email') value = value.replace(/^(.{0,3})[^@]*/, '$1***');
        cell.textContent = value;
        tr.append(cell);
      });
      return tr;
    }));
    setStatus('answer', '');
  }

  async function run(section, waiting, work) {
    if (busy) return;
    busy = true;
    updateControls();
    setStatus(section, waiting);
    try {
      if (!globalThis.crypto?.subtle) throw new Error('cryptoError');
      await work();
    } catch (error) {
      const key = Object.hasOwn(messages, error.message) ? error.message : 'unexpected';
      setStatus(section, key);
    } finally {
      busy = false;
      updateControls();
    }
  }

  function submit(section, waiting, work) {
    element(section).addEventListener('submit', event => {
      event.preventDefault();
      void run(section, waiting, work);
    });
  }

  function newSample() {
    return run('sample', 'preparing', async () => {
      if (!makeRow) {
        try {
          const response = await fetch('./tables.json');
          if (!response.ok) throw new Error();
          makeRow = makeGenerator(await response.json());
        } catch {
          throw new Error('tablesError');
        }
      }
      baseRows = await generateRows(makeRow, SAMPLE_ROWS);
      planted = undefined;
      renderSample(baseRows);
      setStatus('sample', '');
      setStatus('download', '');
      setStatus('plant', '');
    });
  }

  element('sample-button').addEventListener('click', newSample);
  consent.addEventListener('change', updateControls);
  submit('download', 'downloading', async () => {
    if (!consent.checked || !baseRows.length) {
      setStatus('download', '');
      return;
    }
    const count = element('rows').valueAsNumber;
    if (!Number.isInteger(count) || count < 1 || count > MAX_ROWS) throw new Error('invalidRows');
    const rows = baseRows.slice(0, count);
    if (count > rows.length) rows.push(...await generateRows(makeRow, count - rows.length));
    if (consent.checked) {
      saveFile(recordsCsv(rows), 'mud-records.csv');
      setStatus('download', 'downloaded');
    } else {
      setStatus('download', '');
    }
  });

  submit('plant', 'planting', async () => {
    planted = await plantDecoys(baseRows, makeRow, DECOY_COUNT, element('location').value);
    renderSample(planted.rows);
    setStatus('plant', 'planted');
  });

  element('answer-button').addEventListener('click', () => {
    const positions = [];
    planted.rows.forEach((row, index) => {
      if (row === baseRows[index]) return;
      sampleBody.rows[index].classList.add('decoy');
      positions.push(index + 1);
    });
    setStatus('answer', 'answer', positions.join(', '));
  });

  element('decoy-csv').addEventListener('click', () => {
    if (consent.checked && planted) saveFile(recordsCsv(planted.rows), 'mud-records-with-decoys.csv');
  });
  element('ledger').addEventListener('click', () => {
    if (consent.checked && planted) {
      const blob = new Blob([JSON.stringify(planted.ledger, null, 2) + '\n'], {type: 'application/json'});
      saveFile(blob, 'mud-decoy-ledger.json');
    }
  });

  submit('compare', 'comparing', async () => {
    const [ledger, csv] = await Promise.all([readFile(ledgerFile.files[0]), readFile(csvFile.files[0])]);
    const result = await compareCsv(ledger, csv);
    setStatus('compare', 'compared', result.location, result.matched, result.total);
  });
  for (const file of [ledgerFile, csvFile]) {
    file.addEventListener('change', () => setStatus('compare', ''));
  }

  originFile.addEventListener('change', () => {
    const file = originFile.files[0];
    if (!file) {
      setStatus('origin', '');
      return;
    }
    void run('origin', 'comparing', async () => {
      const {matched, total, marked} = await verifyOrigin(await readFile(file));
      setStatus('origin', marked ? 'originMarked' : 'originUnclear', matched, total);
    });
  });

  void newSample();
}

if (typeof document !== 'undefined') startPage();
