from fastapi.testclient import TestClient

from mud import web
from mud.simulator import simulate
from mud.storage import write_json


def test_pages_and_security_headers_without_results(workdir, monkeypatch):
    monkeypatch.setattr(web, 'RESULTS', workdir)
    monkeypatch.setattr(web, 'CONFIGS', workdir)
    write_json(workdir / 'official_services.json', [])
    with TestClient(web.app) as client:
        for path in ('/', '/privacy', '/static/style.css'):
            response = client.get(path)
            assert response.status_code == 200
            assert "default-src 'self'" in response.headers['Content-Security-Policy']
            assert response.headers['X-Content-Type-Options'] == 'nosniff'
            assert response.headers['Referrer-Policy'] == 'no-referrer'
            assert 'Set-Cookie' not in response.headers
        assert '측정 전' in client.get('/').text
        assert '등록된 서비스가 없습니다.' in client.get('/privacy').text
        assert client.post('/').status_code == 405


def test_aggregate_charts_and_privacy_links(workdir, monkeypatch):
    monkeypatch.setattr(web, 'RESULTS', workdir)
    monkeypatch.setattr(web, 'CONFIGS', workdir)
    simulate(workdir / 'simulation.json', n=100)
    write_json(workdir / 'official_services.json', [
        {'name': '서비스 <예시>', 'url': 'https://example.org'},
        {'name': '잘못된 주소', 'url': 'javascript:void(0)'},
    ])
    with TestClient(web.app) as client:
        response = client.get('/')
        assert response.status_code == 200
        assert '<polygon class="profit-band"' in response.text
        assert '<rect class="bar-low"' in response.text
        privacy = client.get('/privacy').text
        assert '서비스 &lt;예시&gt;' in privacy
        assert '잘못된 주소' not in privacy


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

def test_api_blocks_repeated_wrong_keys(workdir, monkeypatch):
    import importlib

    monkeypatch.setenv('MUD_ENABLE_ORG_API', '1')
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