import json
from html.parser import HTMLParser
from pathlib import Path

from scripts.build_site_tables import site_tables


ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / 'site'
REPOSITORY = 'https://github.com/project-mud-kr/project-mud'
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
       "img-src 'self' data:; base-uri 'none'; form-action 'none'")


def test_tables_match_distributions():
    source = json.loads((ROOT / 'configs/distributions.json').read_text(encoding='utf-8'))
    published = json.loads((SITE / 'tables.json').read_text(encoding='utf-8'))
    assert published == site_tables(source)
    assert 'jobs' not in published and 'domains' not in published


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
