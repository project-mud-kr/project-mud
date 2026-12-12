from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import re
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[1]
spec = spec_from_file_location('build_readme_charts', ROOT / 'scripts/build_readme_charts.py')
charts = module_from_spec(spec)
spec.loader.exec_module(charts)


def test_charts_are_valid_svg_and_repeatable(tmp_path):
    made, skipped = charts.build(ROOT / 'results', tmp_path / 'a')
    charts.build(ROOT / 'results', tmp_path / 'b')
    assert len(made) == 16 and not skipped
    for name in made:
        data = (tmp_path / 'a' / name).read_bytes()
        assert (b'<desc>' in data) == name.startswith(('principle-vault', 'principle-honey'))
        assert data == (tmp_path / 'b' / name).read_bytes()
        assert b'\r' not in data and b'<script' not in data and b'href' not in data
        assert ElementTree.fromstring(data).tag == '{http://www.w3.org/2000/svg}svg'
        assert not re.search(rb'\d{6}-?\d{7}', data)


def test_charts_without_results_are_skipped(tmp_path):
    made, skipped = charts.build(tmp_path / 'none', tmp_path / 'out')
    assert sorted(made) == ['principle-decoy.en.svg', 'principle-decoy.svg',
                            'principle-honey-mode.en.svg', 'principle-honey-mode.svg',
                            'principle-mix.en.svg', 'principle-mix.svg',
                            'principle-vault.en.svg', 'principle-vault.svg']
    assert len(skipped) == 8


def test_readme_images_exist():
    for readme in ('README.md', 'README.en.md'):
        images = re.findall(r'<img src="(docs/img/[^"]+)" alt="[^"]+"',
                            (ROOT / readme).read_text(encoding='utf-8'))
        assert len(images) == 8 and all((ROOT / image).is_file() for image in images)
