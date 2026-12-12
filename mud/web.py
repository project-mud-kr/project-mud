from collections import OrderedDict
from datetime import date
import hashlib
import os
from pathlib import Path
import re
from time import monotonic
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .honeytoken import HoneytokenStore
from .honeytoken_web import MAX_VISITORS, _RateLimiter, create_router as honeytoken_routes, visitor_address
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


def _profit_chart(sweep):
    if not sweep:
        return None
    low = min(0, *(point['interval_95'][0] for point in sweep))
    high = max(0, *(point['interval_95'][1] for point in sweep))
    span = high - low or 1

    def y(value):
        return round(20 + (high - value) / span * 218, 2)

    def points(series):
        return ' '.join(f"{68 + p['rate'] * 520 / 0.99:.2f},{y(value):.2f}" for p, value in series)

    return {
        'mean': points((point, point['mean']) for point in sweep),
        'band': points([(point, point['interval_95'][0]) for point in sweep]
                       + [(point, point['interval_95'][1]) for point in reversed(sweep)]),
        'zero': y(0),
        'y_ticks': [(y(value), f'{value:,.0f}') for value in (high, (low + high) / 2, low)],
        'x_ticks': [(68 + rate * 520 / 99, f'{rate}%') for rate in (0, 25, 50, 75, 99)],
    }


def _sensitivity_chart(entries):
    width = max((abs(entry[key]) for entry in entries for key in ('low_change', 'high_change')), default=0) or 1
    rows = []
    for index, entry in enumerate(entries):
        bars = []
        for field in ('low_change', 'high_change'):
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
}


def _number(source, *keys):
    for key in keys:
        source = source.get(key) if isinstance(source, dict) else None
    return source if type(source) in (int, float) else None


def _summary(simulation, distinguish, benchmark, validation, honeytoken):
    # 맨 위 요약 칸. 결과 파일에 없는 값은 None으로 두고 화면에서 따로 표시한다.
    break_even = _number(simulation, 'break_even_rate')
    scores = [_number(distinguish, 'scores', 'a_to_b', model, 'auc')
              for model in ('logistic', 'hist_gradient_boosting')]
    scores = [score for score in scores if score is not None]
    return {
        'break_even': break_even,
        'rows': _number(validation, 'rows'),
        'passed': validation.get('passed') if isinstance(validation, dict) else None,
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
    simulation = _read(RESULTS / 'simulation.json', dict)
    health = _read(RESULTS / 'health.json', dict) or {}
    status = health.get('status')
    distinguish = _read(RESULTS / 'distinguish.json', dict)
    benchmark = _read(RESULTS / 'benchmark.json', dict)
    validation = _read(RESULTS / 'validation.json', dict)
    honeytoken = _honeytoken_summary(_read(RESULTS / 'honeytoken.json', dict))
    context = {
        'summary': _summary(simulation, distinguish, benchmark, validation, honeytoken),
        'labels': PARAMETER_LABELS,
        'simulation': simulation,
        'profit': _profit_chart(simulation.get('sweep', [])) if simulation else None,
        'sensitivity': _sensitivity_chart(simulation.get('sensitivity', [])) if simulation else None,
        'distinguish': distinguish,
        'benchmark': benchmark,
        'validation': validation,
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
