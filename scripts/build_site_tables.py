import json
from pathlib import Path
from shutil import copyfile


ROOT = Path(__file__).resolve().parents[1]
TABLES = (
    'surnames', 'first_syllables', 'last_syllables', 'genders', 'age_bands',
    'sido', 'sigungu', 'surname_romanization', 'given_romanization',
    'email_domains', 'account_groups', 'password_patterns',
    'password_words_ko', 'password_words_en',
)


def site_tables(distributions):
    return {
        'as_of': distributions['as_of'],
        **{key: distributions[key]['values'] for key in TABLES},
        'password_variations': {
            key: distributions['password_variations'][key]
            for key in ('suffix_rate', 'uppercase_rate')
        },
    }


if __name__ == '__main__':
    source = json.loads((ROOT / 'configs/distributions.json').read_text(encoding='utf-8'))
    output = json.dumps(site_tables(source), ensure_ascii=False, indent=2) + '\n'
    (ROOT / 'site/tables.json').write_text(output, encoding='utf-8', newline='\n')
    profiles = ROOT / 'site/profiles'
    profiles.mkdir(exist_ok=True)
    for source in (ROOT / 'configs/profiles').glob('*.json'):
        copyfile(source, profiles / source.name)
