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
