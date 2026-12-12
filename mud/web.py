from collections import OrderedDict
from datetime import date, timedelta
import hashlib
from math import isfinite
import os
from pathlib import Path
import re
from time import monotonic
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import usage
from .honeytoken import HoneytokenStore
from .honeytoken_web import MAX_VISITORS, _RateLimiter, create_router as honeytoken_routes, visitor_address
from .detection import detection_probability
from .storage import CONFIGS, RESULTS, read_json


APP_FILES = Path(__file__).resolve().parent
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, error: RequestValidationError):
    detail = []
    for item in error.errors():
        loc = item["loc"]
        # 허용하지 않는 필드의 이름은 요청에서 넘어온 값이다.
        if item["type"] == "extra_forbidden":
            loc = loc[:-1]
        detail.append({"loc": loc, "type": item["type"]})
    return JSONResponse({"detail": detail}, status_code=422)


# 기업 연동 API는 운영자가 MUD_ENABLE_ORG_API=1로 켤 때만 연다. 꺼져 있으면 /api 주소 자체가 없다.
if os.environ.get('MUD_ENABLE_ORG_API') == '1':
    from . import org_api

    app.include_router(honeytoken_routes(HoneytokenStore(), on_hit=org_api.record_link_hit))
    app.include_router(org_api.router)
else:
    app.include_router(honeytoken_routes(HoneytokenStore()))
app.mount('/static', StaticFiles(directory=APP_FILES / 'static'), name='static')
templates = Jinja2Templates(directory=APP_FILES / 'templates')


def _read(path, kind):
    try:
        result = read_json(path)
    except (OSError, ValueError):
        return None
    return result if isinstance(result, kind) else None


def _line_chart(rows, x_key, series, *, x_max=1, counts=False, money=False, break_even=None, band=()):
    values = [(_number(row, x_key), [_number(row, key) for _, key in series]) for row in rows]
    values = sorted(((x, ys) for x, ys in values if x is not None and 0 <= x <= x_max),
                    key=lambda pair: pair[0])
    heights = [y for _, ys in values for y in ys if y is not None]
    if not heights:
        return None
    heights.extend(y for _, y in band)
    low, high = (min(0, min(heights)), max(0, max(heights))) if money else (0, 1)
    span = high - low or 1

    def x(value):
        return round(68 + value / (x_max or 1) * 520, 2)

    def y(value):
        return round(20 + (high - value) / span * 218, 2)

    def points(coords):
        return ' '.join(f'{px},{py}' for px, py in coords)

    lines = []
    for index, (label, _) in enumerate(series):
        runs = [[]]
        for px, ys in values:
            height = ys[index]
            if height is not None:
                runs[-1].append((x(px), y(height)))
            elif runs[-1]:
                runs.append([])
        paths = [points(run) for run in runs if len(run) > 1]
        dots = [run[0] for run in runs if len(run) == 1]
        if paths or dots:
            lines.append({'label': label, 'variant': 'alternate' if index else 'primary',
                          'paths': paths, 'dots': dots})

    if counts:
        steps = min(4, x_max) or 1
        x_ticks = [(x(value), f'{value:,}') for value in sorted({i * x_max // steps for i in range(steps + 1)})]
    else:
        x_ticks = [(x(value), f'{value:.0%}') for value in (0, .25, .5, .75, x_max)]
    marker = None
    if break_even is not None and 0 <= break_even <= x_max:
        marker = {'x': x(break_even), 'label': f'손익분기 {break_even:.1%}',
                  'left': break_even > x_max / 2}
    return {
        'lines': lines, 'band': points((x(px), y(py)) for px, py in band),
        'zero': y(0) if money else None, 'marker': marker, 'x_ticks': x_ticks,
        'y_ticks': [(y(value), f'{value:,.0f}' if money else f'{value:.0%}')
                    for value in dict.fromkeys((high, (low + high) / 2, low))],
    }


def _profit_chart(sweep):
    intervals = []
    for row in sweep:
        rate = _number(row, 'rate')
        bounds = row.get('interval_95') if isinstance(row, dict) else None
        if rate is not None and 0 <= rate <= .99 and isinstance(bounds, list) and len(bounds) == 2:
            low, high = (_number(value) for value in bounds)
            if low is not None and high is not None:
                intervals.append((rate, low, high))
    intervals.sort()
    band = [(x, low) for x, low, _ in intervals] + [(x, high) for x, _, high in reversed(intervals)]
    return _line_chart(sweep, 'rate', [('평균', 'mean')], x_max=.99, money=True, band=band)


def _decoy_chart(simulation):
    parameters = simulation.get('parameters')
    values = {}
    for name, index in (('m', 2), ('u', 1), ('d', 1)):
        bounds = parameters.get(name) if isinstance(parameters, dict) else None
        if not isinstance(bounds, list) or len(bounds) <= index:
            return None
        values[name] = _number(bounds[index])
    if (values['m'] is None or values['m'] < 0
            or any(values[key] is None or not 0 <= values[key] <= 1 for key in ('u', 'd'))):
        return None
    maximum = int(values['m'])
    step = max(1, (maximum + 99) // 100)
    rows = [{'count': count, 'probability': detection_probability(count, values['u'], values['d'])}
            for count in (*range(0, maximum, step), maximum)]
    return _line_chart(rows, 'count', [('감지 확률', 'probability')], x_max=maximum, counts=True)


def _sensitivity_chart(entries):
    fields = ('low_change', 'high_change')
    entries = [entry for entry in entries if isinstance(entry, dict)
               and isinstance(entry.get('parameter'), str)
               and all(_number(entry, key) is not None for key in fields)]
    width = max((abs(entry[key]) for entry in entries for key in fields), default=0) or 1
    rows = []
    for index, entry in enumerate(entries):
        bars = []
        for field in fields:
            value = entry[field] * 228 / width
            bars.append({'x': round(331 + min(value, 0), 2), 'width': round(abs(value), 2)})
        rows.append({'entry': entry, 'y': 32 + 32 * index, 'bars': bars})
    return {'rows': rows, 'height': 35 + 32 * len(rows)}


def _notice_summary(report):
    if report is None or not isinstance(report.get('notices'), list):
        return None
    items = []
    for item in report['notices']:
        if not isinstance(item, dict) or not all(isinstance(item.get(k), str) and item[k]
                                                 for k in ('link', 'title', 'source')):
            continue
        try:
            link = urlsplit(item['link'])
        except ValueError:
            continue
        if link.scheme in ('http', 'https') and link.hostname and link.username is None:
            # 공지 주소가 http로 오는 출처가 있어 화면에는 https 주소로 바꿔 싣는다.
            entry = {key: item[key] for key in ('title', 'source')}
            entry['link'] = link._replace(scheme='https').geturl()
            published = item.get('published_at')
            entry['date'] = published[:10] if isinstance(published, str) and re.fullmatch(
                r'[0-9]{4}-[0-9]{2}-[0-9]{2}.*', published) else ''
            items.append(entry)
    status = report.get('status')
    return {'entries': items[:50], 'status': status if status in ('완료', '일부 실패', '실패') else None}


def _honeytoken_summary(report):
    counts = ('tokens', 'active', 'detected_tokens')
    if report is None or any(type(report.get(key)) is not int or report[key] < 0 for key in counts):
        return None
    daily = report.get('daily_detections')
    if not isinstance(daily, dict):
        return None
    return {**{key: report[key] for key in counts}, 'daily': [
        (day, count) for day, count in sorted(daily.items(), reverse=True)
        if re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', day) and type(count) is int and count >= 0
    ]}


# 연구용 기호를 화면에서 쉬운 말로 바꿔 보여 준다.
PARAMETER_LABELS = {
    'N': '훔친 자료 건수', 'p0': '악용에 성공할 확률', 'V': '한 건으로 버는 돈',
    'Cv': '한 건을 확인하는 비용', 'Cf': '준비에 드는 고정 비용', 'Cc': '가짜를 걸러내는 비용',
    'TPR': '가짜를 가짜로 맞히는 비율', 'FPR': '진짜를 가짜로 잘못 보는 비율',
    'm': '심은 미끼 수', 'u': '미끼를 써 보는 비율', 'd': '미끼를 쓸 때 감지될 확률',
    'L': '감지 뒤 남는 가치 비율',
}
CONDITION_LABELS = {
    'a_to_a': 'A로 배우고 A를 시험', 'b_to_b': 'B로 배우고 B를 시험',
    'a_to_b': 'A로 배우고 B를 시험', 'variant_to_variant': '변형 묶음으로 배우고 시험',
}
MODEL_LABELS = {
    'logistic': '로지스틱 회귀', 'hist_gradient_boosting': '히스토그램 부스팅',
}


def _number(source, *keys):
    for key in keys:
        source = source.get(key) if isinstance(source, dict) else None
    return source if type(source) in (int, float) and isfinite(source) else None


def _array(source, *keys):
    for key in keys:
        source = source.get(key) if isinstance(source, dict) else None
    return source if isinstance(source, list) else []


def _auc_rows(distinguish):
    rows = []
    for condition, label in CONDITION_LABELS.items():
        for model, name in MODEL_LABELS.items():
            path = ('scores', condition, model)
            auc = _number(distinguish, *path, 'auc')
            if auc is not None and 0 <= auc <= 1:
                rows.append({'condition': label, 'model': name, 'auc': auc, 'width': 320 * auc,
                             'tpr': _number(distinguish, *path, 'TPR'),
                             'fpr': _number(distinguish, *path, 'FPR')})
    return rows


def _distribution_chart(validation, key):
    groups = {}
    for row in _array(validation, 'chi_square', key, 'groups'):
        observed, expected = (_number(row, field) for field in ('observed', 'expected'))
        if observed is None or expected is None or min(observed, expected) < 0:
            continue
        label = row.get('group')
        if type(label) is int and key == 'age':
            label = f'{label // 10 * 10}대'
        if isinstance(label, str) and label:
            total_observed, total_expected = groups.get(label, (0, 0))
            groups[label] = (total_observed + observed, total_expected + expected)
    if not groups:
        return None
    scale = max(max(pair) for pair in groups.values())
    return {'rows': [
        {'label': label, 'observed': observed, 'expected': expected,
         'bars': [round(296 * value / (scale or 1), 2) for value in (observed, expected)]}
        for label, (observed, expected) in groups.items()
    ], 'max': scale}


def _summary(simulation, distinguish, benchmark, validation, honeytoken, sweep):
    # 맨 위 요약 칸. 결과 파일에 없는 값은 None으로 두고 화면에서 따로 표시한다.
    break_even = _number(simulation, 'break_even_rate')
    scores = [_number(distinguish, 'scores', 'a_to_b', model, 'auc')
              for model in ('logistic', 'hist_gradient_boosting')]
    scores = [score for score in scores if score is not None]
    baseline = next((_number(point, 'mean') for point in sweep if _number(point, 'rate') == 0), None)
    reference = _number(simulation, 'reference', 'mean')
    reduction = None
    if baseline is not None and baseline > 0 and reference is not None and _number(simulation, 'reference', 'rate') == .5:
        reduction = (baseline - reference) / baseline
    return {
        'break_even': break_even,
        'reduction': reduction,
        'rows': _number(validation, 'rows'),
        'passed': validation.get('passed'),
        'speed': _number(benchmark, 'rows_per_second'),
        'auc': max(scores) if scores else None,
        'tokens': honeytoken['active'] if honeytoken else None,
        'detected': honeytoken['detected_tokens'] if honeytoken else None,
    }


# 한 주소에서 1분에 보낼 수 있는 요청 수. 넘으면 429를 돌려준다. 0이면 끈다.
PAGE_LIMIT = _RateLimiter(int(os.environ.get('MUD_PAGE_RATE_LIMIT', '120')))
MAX_URL_LENGTH = 512
# API 키를 계속 틀리는 주소는 10분 동안 API를 쓰지 못한다(1분에 10번 틀리면 차단).
AUTH_FAILURES = _RateLimiter(10)
AUTH_BLOCK_SECONDS = 600
_blocked = OrderedDict()
_TOKEN_ROUTE = re.compile(r'/t/[^/]+')


def _visitor(request):
    # 접속 주소 원문은 남기지 않고, 날마다 바뀌는 짧은 지문만 메모리에 둔다.
    address = visitor_address(request)
    return hashlib.sha256(f'{date.today()}\0{address}'.encode()).hexdigest()[:12]


def _usage_summary():
    today = usage.korea_date()
    views = usage.read_views()
    days = [(today - timedelta(days=offset)).isoformat() for offset in range(29, -1, -1)]
    counts = [views.get(day, 0) for day in days]
    maximum = max(counts)
    bars = []
    for index, (day, count) in enumerate(zip(days, counts)):
        height = round(100 * count / (maximum or 1), 2)
        bars.append({'day': day, 'count': count, 'x': 15 + index * 14,
                     'y': 120 - height, 'height': height})
    github = _read(RESULTS / 'usage.json', dict) or {}
    if not (isinstance(github.get('date'), str) and
            all(type(github.get(key)) is int and github[key] >= 0 for key in ('stars', 'forks'))):
        github = None
    return {'today': counts[-1], 'week': sum(counts[-7:]), 'total': sum(views.values()),
            'bars': bars, 'maximum': maximum, 'github': github}


@app.middleware('http')
async def security_headers(request, call_next):
    path = request.scope['path']
    raw_path = request.scope.get('raw_path')
    if raw_path is None:
        raw_path = path.encode('utf-8')
    api = path.startswith('/api/')
    visitor = _visitor(request)
    now = monotonic()
    while _blocked and next(iter(_blocked.values())) <= now:
        _blocked.popitem(last=False)
    if len(raw_path) + len(request.scope['query_string']) > MAX_URL_LENGTH:
        response = Response(status_code=414)
    elif api and visitor in _blocked:
        response = Response(status_code=429, headers={'Retry-After': str(AUTH_BLOCK_SECONDS)})
    elif request.method not in ('GET', 'HEAD') and not api:
        # 공개 화면은 읽기 전용이다. 읽기 외의 요청은 앱 코드에 닿기 전에 거절한다.
        response = Response(status_code=405, headers={'Allow': 'GET, HEAD'})
    elif PAGE_LIMIT.limit and not _TOKEN_ROUTE.fullmatch(path) and not PAGE_LIMIT.allow(visitor):
        # 미끼 주소(/t/)는 자체 제한이 있고, 응답이 달라지면 미끼인 것이 드러나므로 여기서 막지 않는다.
        response = Response(status_code=429, headers={'Retry-After': '60'})
    else:
        response = await call_next(request)
        if (path == '/' and request.method == 'GET' and response.status_code == 200
                and not usage.is_automated(request.headers.get('user-agent', ''))):
            try:
                await run_in_threadpool(usage.record_view, usage.korea_date())
            except Exception:
                # 집계에 실패해도 준비한 화면은 그대로 보낸다.
                pass
        if api and response.status_code == 401 and not AUTH_FAILURES.allow(visitor):
            _blocked[visitor] = monotonic() + AUTH_BLOCK_SECONDS
            _blocked.move_to_end(visitor)
            if len(_blocked) > MAX_VISITORS:
                _blocked.popitem(last=False)
    response.headers['Content-Security-Policy'] = (
        "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
    )
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Referrer-Policy'] = 'no-referrer'
    response.headers['Permissions-Policy'] = 'camera=(), microphone=(), geolocation=(), interest-cohort=()'
    response.headers['Cross-Origin-Opener-Policy'] = 'same-origin'
    response.headers['Cross-Origin-Resource-Policy'] = 'same-origin'
    if not path.startswith('/static/'):
        response.headers.setdefault('Cache-Control', 'no-store')
    return response


@app.get('/')
def dashboard(request: Request):
    simulation = _read(RESULTS / 'simulation.json', dict) or {}
    health = _read(RESULTS / 'health.json', dict) or {}
    status = health.get('status')
    distinguish = _read(RESULTS / 'distinguish.json', dict)
    benchmark = _read(RESULTS / 'benchmark.json', dict)
    validation = _read(RESULTS / 'validation.json', dict) or {}
    honeytoken = _honeytoken_summary(_read(RESULTS / 'honeytoken.json', dict))
    sweep = _array(simulation, 'sweep')
    cross_check = _array(simulation, 'cross_check_sensitivity')
    cross_rows = [
        {'X': _number(row, 'X'), 'mean': _number(row, 'reference_mean'),
         'break_even': _number(row, 'break_even_rate'), 'unreached': row.get('break_even_rate') == '없음'}
        for row in cross_check if _number(row, 'X') is not None
    ]
    violations = validation.get('violations')
    context = {
        'usage': _usage_summary(),
        'summary': _summary(simulation, distinguish, benchmark, validation, honeytoken, sweep),
        'labels': PARAMETER_LABELS,
        'profit': _profit_chart(sweep),
        'profit_chance': _line_chart(sweep, 'rate', [('이익을 볼 확률', 'probability_positive')],
                                    x_max=.99, break_even=_number(simulation, 'break_even_rate')),
        'strategies': _line_chart(sweep, 'rate', [('그냥 파는 도둑', 'unfiltered_mean'),
                                               ('가짜를 가려내는 도둑', 'filtered_mean')],
                                  x_max=.99, money=True),
        'cross_chart': _line_chart(cross_check, 'X', [('손익분기 가짜 비율', 'break_even_rate')]),
        'cross_rows': cross_rows,
        'decoy_chart': _decoy_chart(simulation),
        'sensitivity': _sensitivity_chart(_array(simulation, 'sensitivity')),
        'auc_rows': _auc_rows(distinguish),
        'threshold': _number(distinguish, 'threshold'),
        'region_chart': _distribution_chart(validation, 'sido'),
        'age_chart': _distribution_chart(validation, 'age'),
        'validation_stats': {
            'person_id': _number(validation, 'duplicate_rates', 'person_id', 'rate'),
            'composite': _number(validation, 'duplicate_rates', 'name_birth_date_sigungu', 'rate'),
            'sido': _number(validation, 'chi_square', 'sido', 'statistic'),
            'age': _number(validation, 'chi_square', 'age', 'statistic'),
        },
        'violations': [(key, count) for key, count in violations.items()
                       if _number(count) is not None and count > 0] if isinstance(violations, dict) else [],
        'benchmark': {key: _number(benchmark, key) for key in (
            'rows', 'seconds', 'rows_per_second', 'peak_memory_bytes', 'disk_bytes', 'workers')},
        'notices': _notice_summary(_read(RESULTS / 'notices.json', dict)),
        'health_status': status if status in ('정상', '주의') else None,
        'honeytoken': honeytoken,
    }
    return templates.TemplateResponse(request, 'dashboard.html', context)


@app.get('/privacy')
def privacy(request: Request):
    entries = _read(CONFIGS / 'official_services.json', list) or []
    services = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get('url'), str) or not entry.get('name'):
            continue
        try:
            link = urlsplit(entry['url'])
        except ValueError:
            continue
        if link.scheme == 'https' and link.hostname:
            services.append(entry)
    return templates.TemplateResponse(request, 'privacy.html', {'services': services})
