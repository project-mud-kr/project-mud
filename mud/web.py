from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .honeytoken_web import router as honeytoken_router
from .storage import CONFIGS, RESULTS, read_json


APP_FILES = Path(__file__).resolve().parent
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(honeytoken_router)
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


@app.middleware('http')
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers['Content-Security-Policy'] = (
        "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
    )
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response


@app.get('/')
def dashboard(request: Request):
    simulation = _read(RESULTS / 'simulation.json', dict)
    context = {
        'simulation': simulation,
        'profit': _profit_chart(simulation.get('sweep', [])) if simulation else None,
        'sensitivity': _sensitivity_chart(simulation.get('sensitivity', [])) if simulation else None,
        'distinguish': _read(RESULTS / 'distinguish.json', dict),
        'benchmark': _read(RESULTS / 'benchmark.json', dict),
        'validation': _read(RESULTS / 'validation.json', dict),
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
