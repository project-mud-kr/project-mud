from datetime import date

from fastapi.testclient import TestClient
import pytest
from starlette.requests import Request

from mud import usage, web
from mud.honeytoken_web import visitor_address
from mud.simulator import simulate
from mud.storage import write_json


@pytest.fixture(autouse=True)
def isolated_usage_db(workdir, monkeypatch):
    monkeypatch.setattr(usage, 'DB_PATH', workdir / 'usage.sqlite3')


def test_pages_and_security_headers_without_results(workdir, monkeypatch):
    monkeypatch.setattr(web, 'RESULTS', workdir)
    monkeypatch.setattr(web, 'CONFIGS', workdir)
    write_json(workdir / 'official_services.json', [])
    with TestClient(web.app, headers={'User-Agent': 'uptime'}) as client:
        for path in ('/', '/privacy', '/static/style.css'):
            response = client.get(path)
            assert response.status_code == 200
            assert "default-src 'self'" in response.headers['Content-Security-Policy']
            assert response.headers['X-Content-Type-Options'] == 'nosniff'
            assert response.headers['Referrer-Policy'] == 'no-referrer'
            assert 'Set-Cookie' not in response.headers
        dashboard = client.get('/')
        assert dashboard.status_code == 200
        assert '측정 전' in dashboard.text
        assert '어떻게 막나' in dashboard.text
        assert '훔쳐 간 뒤에도 쓸 수 없게' in dashboard.text
        assert '<svg' not in dashboard.text
        assert '등록된 서비스가 없습니다.' in client.get('/privacy').text
        assert client.post('/').status_code == 405


def test_dashboard_usage_counts_only_successful_human_gets(workdir, monkeypatch):
    monkeypatch.setattr(web, 'RESULTS', workdir)
    monkeypatch.setattr(usage, 'korea_date', lambda: date(2026, 12, 12))
    monkeypatch.setattr(web, 'PAGE_LIMIT', web._RateLimiter(6))
    with TestClient(web.app) as client:
        first = client.get('/')
        assert first.status_code == 200
        assert '아직 집계가 없습니다' in first.text
        assert 'GitHub 별표' not in first.text
        assert client.get('/').status_code == 200
        assert client.get('/').status_code == 200
        assert client.head('/').status_code < 500
        assert client.get('/', headers={'User-Agent': 'ExampleBot'}).status_code == 200
        page = client.get('/', headers={'User-Agent': 'Uptime monitor'}).text
        assert client.get('/').status_code == 429
    assert usage.read_views() == {'2026-12-12': 3}
    assert '<dt>오늘 조회수</dt><dd>3회</dd>' in page
    assert '<dt>최근 7일 조회수</dt><dd>3회</dd>' in page
    assert '<dt>누적 조회수</dt><dd>3회</dd>' in page
    chart = page.split('<title id="usage-title">', 1)[1].split('</svg>', 1)[0]
    assert 'id="usage-desc"' in chart
    assert chart.count('<rect') == 30
    assert '최근 30일 날짜별 조회수 표' in page
    assert '<th scope="row">2026-11-13</th><td>0회</td>' in page
    assert '<th scope="row">2026-12-12</th><td>3회</td>' in page
    assert '<script' not in page
    assert ' style=' not in page


def test_dashboard_github_metrics_and_failed_view_write(workdir, monkeypatch):
    monkeypatch.setattr(web, 'RESULTS', workdir)
    monkeypatch.setattr(web, 'PAGE_LIMIT', web._RateLimiter(0))
    write_json(workdir / 'usage.json', {
        'date': '2026-12-12', 'stars': 12, 'forks': 3, 'watchers': 2,
    })

    def denied(day):
        raise PermissionError('읽기 전용 폴더')

    monkeypatch.setattr(usage, 'record_view', denied)
    with TestClient(web.app) as client:
        response = client.get('/')
        assert response.status_code == 200
        assert '<dt>GitHub 별표</dt><dd>12개</dd>' in response.text
        assert '<dt>GitHub 포크</dt><dd>3개</dd>' in response.text
        assert '<dt>GitHub 수집 날짜</dt><dd>2026-12-12</dd>' in response.text
        assert '방문자를 구분하는 정보를 저장하지 않고 날짜별 합계만 셉니다' in client.get('/privacy').text
    assert not usage.DB_PATH.exists()


def test_aggregate_charts_and_privacy_links(workdir, monkeypatch):
    monkeypatch.setattr(web, 'RESULTS', workdir)
    monkeypatch.setattr(web, 'CONFIGS', workdir)
    simulation = simulate(workdir / 'simulation.json', n=100)
    write_json(workdir / 'distinguish.json', {'scores': {
        'a_to_b': {'logistic': {'auc': 0.5}},
        'variant_to_variant': {'hist_gradient_boosting': {'auc': 0.75}},
    }})
    write_json(workdir / 'validation.json', {'chi_square': {
        'sido': {'groups': [{'group': '서울특별시', 'observed': 3, 'expected': 4}]},
        'age': {'groups': [{'group': age, 'observed': 1, 'expected': 2} for age in (20, 21)]},
    }})
    write_json(workdir / 'official_services.json', [
        {'name': '서비스 <예시>', 'url': 'https://example.org'},
        {'name': '잘못된 주소', 'url': 'javascript:void(0)'},
    ])
    with TestClient(web.app) as client:
        response = client.get('/')
        assert response.status_code == 200
        page = response.text
        titles = ('한눈에 보기', '어떻게 막나', '지금 상황', '효과', '가짜의 품질', '만드는 속도', '한계')
        positions = [page.index(f'>{title}</h2>') for title in titles]
        assert positions == sorted(positions)
        assert '변형 묶음으로 배우고 시험' in page
        assert '20대 · 실제 2건 · 기대 4건' in page
        assert '손익분기' in page
        baseline = simulation['sweep'][0]['mean']
        reduction = (baseline - simulation['reference']['mean']) / baseline
        assert f'{reduction:.1%} 감소' in page
        for chart in ('profit', 'profit-chance', 'strategies', 'cross-check', 'decoy-chance',
                      'sensitivity', 'auc', 'region', 'age'):
            assert f'role="img" aria-labelledby="{chart}-title {chart}-desc" viewBox=' in page
            assert f'<title id="{chart}-title">' in page
            assert f'<desc id="{chart}-desc">' in page
        assert '<polygon class="profit-band"' in page
        assert '<rect class="bar-low"' in page
        assert '<polyline class="plot-stroke alternate"' in page
        assert '<line class="auc-reference"' in page
        assert '<script' not in page
        assert ' style=' not in page
        privacy = client.get('/privacy').text
        assert '서비스 &lt;예시&gt;' in privacy
        assert '잘못된 주소' not in privacy


def test_dashboard_renders_only_available_values(workdir, monkeypatch):
    monkeypatch.setattr(web, 'RESULTS', workdir)
    write_json(workdir / 'simulation.json', {
        'sweep': [{'rate': 0, 'mean': 5}, {'rate': 0.5, 'probability_positive': 0}],
        'reference': {'rate': 0.25, 'mean': 4},
        'cross_check_sensitivity': [
            {'X': 0, 'break_even_rate': 0}, {'X': 0.5, 'break_even_rate': '없음'},
            {'X': 1, 'break_even_rate': 0.75},
        ],
        'sensitivity': [{'parameter': 'm', 'low_change': 0}],
    })
    write_json(workdir / 'distinguish.json', {'threshold': 0.5})
    write_json(workdir / 'validation.json', {'chi_square': {'sido': {'statistic': 0}}, 'rows': 0})
    write_json(workdir / 'benchmark.json', {'seconds': 0})
    with TestClient(web.app) as client:
        response = client.get('/')
    assert response.status_code == 200
    page = response.text
    for chart in ('profit', 'profit-chance', 'cross-check'):
        assert f'id="{chart}-title"' in page
    for chart in ('strategies', 'decoy-chance', 'sensitivity', 'auc', 'region', 'age'):
        assert f'id="{chart}-title"' not in page
    cross_plot = page.split('<title id="cross-check-title">', 1)[1].split('</svg>', 1)[0]
    assert cross_plot.count('<circle') == 2
    assert '<polyline' not in cross_plot
    assert '계산 범위 안에 없음' in page
    assert '20.0% 감소' not in page
    assert '0.00초' in page


def test_operations_panels_without_results(workdir, monkeypatch):
    monkeypatch.setattr(web, 'RESULTS', workdir)
    with TestClient(web.app) as client:
        page = client.get('/').text.split('<h2 id="operations">', 1)[1].split('</section>', 1)[0]
        for title in ('서버 상태', '미끼 감지 현황', '최근 보안 공지'):
            assert f'<h3>{title}</h3>' in page
        assert page.count('측정 전') == 3


def test_operations_panels_show_public_fields(workdir, monkeypatch):
    monkeypatch.setattr(web, 'RESULTS', workdir)
    write_json(workdir / 'notices.json', {'status': '완료', 'notices': [
        {'title': '합성 공지 <예시>', 'link': 'https://example.org/notice',
         'source': '테스트 출처', 'body': '공지 본문 표식'},
        {'title': '지원하지 않는 링크', 'link': 'ftp://example.org/notice', 'source': '테스트 출처'},
    ]})
    write_json(workdir / 'health.json', {'status': '정상', 'internal': '운영 내부 표식'})
    write_json(workdir / 'honeytoken.json', {
        'tokens': 1, 'active': 1, 'detected_tokens': 1, 'daily_detections': {'2000-01-01': 1},
        'project': '토큰 내부 표식',
    })
    with TestClient(web.app) as client:
        page = client.get('/').text
        for label in ('합성 공지 &lt;예시&gt;', 'https://example.org/notice', '테스트 출처',
                      'status-ok">정상</p>', '누군가 건드린 미끼', '2000-01-01', '1건'):
            assert label in page
        for label in ('공지 본문 표식', '지원하지 않는 링크', '운영 내부 표식', '토큰 내부 표식'):
            assert label not in page
        assert client.get('/admin').status_code == 404


def test_public_pages_reject_writes_long_urls_and_floods(workdir, monkeypatch):
    monkeypatch.setattr(web, 'RESULTS', workdir)
    monkeypatch.setattr(web, 'PAGE_LIMIT', web._RateLimiter(5))
    with TestClient(web.app) as client:
        response = client.get('/')
        assert response.headers['X-Frame-Options'] == 'DENY'
        assert response.headers['Cache-Control'] == 'no-store'
        assert client.put('/privacy').status_code == 405
        assert client.get('/?' + 'a' * 600).status_code == 414
        assert client.get('/api/v1/placements').status_code == 404
        codes = [client.get('/privacy').status_code for _ in range(8)]
        assert codes.count(200) >= 1 and codes[-1] == 429
        assert client.get('/t/not-a-token').status_code == 204


def test_visitor_groups_and_limits(monkeypatch):
    def request(host):
        return Request({"type": "http", "client": (host, 1)})

    assert visitor_address(request("::ffff:192.0.2.1")) == visitor_address(request("192.0.2.1"))
    assert web._visitor(request("2001:db8:0:1::1")) == web._visitor(request("2001:db8:0:1::2"))
    assert web._visitor(request("2001:db8:0:1::1")) != web._visitor(request("2001:db8:0:2::1"))
    limiter = web._RateLimiter(2, max_entries=3)
    for key in ("a", "a", "b", "c", "d"):
        assert limiter.allow(key)
    assert list(limiter.counts) == ["b", "c", "d"]
    assert len(limiter.requests) == 3

    monkeypatch.setattr(web, "PAGE_LIMIT", web._RateLimiter(3))
    with TestClient(web.app, client=("2001:db8:0:1::1", 1)) as first:
        assert all(first.get("/privacy").status_code == 200 for _ in range(3))
        with TestClient(web.app, client=("2001:db8:0:1::2", 1)) as second:
            assert second.get("/privacy").status_code == 429


def test_url_limit_uses_raw_bytes_and_exempts_only_the_token_route(monkeypatch):
    monkeypatch.setattr(web, "PAGE_LIMIT", web._RateLimiter(2))
    with TestClient(web.app) as client:
        assert client.get("/" + "%61" * 171).status_code == 414
        assert client.get("/x?q=" + "a" * 508).status_code == 404
        assert client.get("/x?q=" + "a" * 509).status_code == 414
        assert client.get("/privacy").status_code == 200
        assert client.get("/t/one/two").status_code == 429
        assert client.get("/t/").status_code == 429
        assert client.get("/t/single").status_code == 204

def test_api_blocks_repeated_wrong_keys(workdir, monkeypatch):
    import importlib

    monkeypatch.setenv('MUD_ENABLE_ORG_API', '1')
    monkeypatch.chdir(workdir)
    module = importlib.reload(web)
    try:
        monkeypatch.setattr(module, 'AUTH_FAILURES', module._RateLimiter(3))
        with TestClient(module.app) as client:
            wrong = {'Authorization': 'Bearer wrong-key'}
            codes = [client.get('/api/v1/placements', headers=wrong).status_code for _ in range(6)]
            assert codes[:3] == [401, 401, 401] and codes[-1] == 429
            assert client.get('/').status_code == 200
    finally:
        monkeypatch.delenv('MUD_ENABLE_ORG_API')
        importlib.reload(web)


def test_block_list_discards_oldest_entries(workdir, monkeypatch):
    import importlib

    monkeypatch.chdir(workdir)
    monkeypatch.setenv("MUD_ENABLE_ORG_API", "1")
    module = importlib.reload(web)
    try:
        monkeypatch.setattr(module, "MAX_VISITORS", 2)
        monkeypatch.setattr(module, "AUTH_FAILURES", module._RateLimiter(0))
        now = 10.0
        monkeypatch.setattr(module, "monotonic", lambda: now)
        with TestClient(module.app, client=("192.0.2.1", 1)) as first:
            path = "/api/v1/placements"
            assert first.get(path).status_code == 401
            with TestClient(module.app, client=("192.0.2.2", 1)) as second:
                assert second.get(path).status_code == 401
                with TestClient(module.app, client=("192.0.2.3", 1)) as third:
                    assert third.get(path).status_code == 401
                assert len(module._blocked) == 2
                assert second.get(path).status_code == 429
                assert first.get(path).status_code == 401
            now += module.AUTH_BLOCK_SECONDS
            assert first.get("/").status_code == 200
            assert not module._blocked
    finally:
        monkeypatch.delenv("MUD_ENABLE_ORG_API")
        importlib.reload(web)

def test_decoy_hit_side_work_never_changes_the_response(workdir, monkeypatch):
    from fastapi import FastAPI
    from mud.honeytoken_web import create_router

    class Store:
        def record(self, token):
            return True

    seen = []

    def failing(token, *, ip=None, user_agent=None):
        seen.append(token)
        raise RuntimeError('boom')

    app = FastAPI()
    app.include_router(create_router(Store(), on_hit=failing))
    monkeypatch.setenv('MUD_HMAC_KEY', 'k' * 48)
    with TestClient(app) as client:
        assert client.get('/t/abc').status_code == 204
    assert seen == ['abc']
