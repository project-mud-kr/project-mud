"""README에 넣는 정적 SVG 그림을 만든다. 표준 라이브러리만 쓴다.

    python scripts/build_readme_charts.py [--results results] [--out docs/img]

같은 입력이면 같은 파일이 나온다. 값이 없는 그래프는 건너뛴다.
"""
import argparse
import json
import math
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr


ROOT = Path(__file__).resolve().parents[1]
FONT = "system-ui, 'Malgun Gothic', 'Apple SD Gothic Neo', 'Noto Sans KR', sans-serif"
W = 720
INK, MUTED, GRID, BG = '#1f2328', '#57606a', '#d0d7de', '#ffffff'
BLUE, PALE, RED, ORANGE = '#0969da', '#b6d8fb', '#cf222e', '#bc4c00'

# 조건·모델 이름은 mud/templates/dashboard.html의 '분류 프로그램이 두 묶음을 가려낼 수 있나'
# 표와 같은 말을 쓴다. variant_to_variant는 그 표에 이름이 없어 docs/METHOD.md 설명으로 붙였다.
T = {
    'ko': {
        'x_rate': '훔친 자료 중 가짜 기록의 비율',
        'profit_title': '가짜가 많을수록 도둑의 평균 이익이 줄어듭니다',
        'profit_y': '세로: 도둑의 이익 (가상 단위, 실제 시세 아님)',
        'profit_mean': '평균 이익',
        'profit_band': '계산 결과의 95%가 든 범위',
        'profit_even': '가짜 {p}%부터 평균 이익이 0 아래',
        'prob_title': '가짜가 많을수록 도둑이 이익을 볼 확률이 낮아집니다',
        'prob_y': '세로: 도둑이 이익을 볼 확률 (가상 계산)',
        'prob_even': '평균 이익 0 (가짜 {p}%)',
        'auc_title': '분류 프로그램이 가짜 묶음을 가려내는지 시험한 결과',
        'auc_key': ('A: 둘 다 현실 비율로 만든 두 가짜 묶음을 비교',
                    'B: 현실 비율 묶음과 비율을 고르게 만든 묶음을 비교'),
        'auc_coin': '0.5 = 동전 던지기 수준',
        'auc_x': '구별 점수(AUC): 1에 가까울수록 잘 가려냄',
        'conditions': {'a_to_a': 'A로 배우고 A를 시험', 'b_to_b': 'B로 배우고 B를 시험',
                       'a_to_b': 'A로 배우고 B를 시험',
                       'variant_to_variant': '이메일 끝 숫자를 지운 묶음으로 배우고 시험'},
        'models': {'logistic': '로지스틱 회귀', 'hist_gradient_boosting': '히스토그램 부스팅'},
        'sido_title': '만든 기록의 지역 비율이 설정한 목표와 맞는지',
        'sido_sub': '가짜 기록 {n}건을 지역별로 센 결과',
        'sido_obs': '만든 기록의 비율',
        'sido_exp': '설정한 목표 비율',
        'sido_goal': '목표',
        'sido_x': '전체 기록 중 비율',
        'mix_title': '가짜를 섞으면 훔친 자료의 값어치가 떨어집니다',
        'mix_rows': ('가짜를 섞지 않은 경우', '가짜를 섞어 둔 경우'),
        'mix_data': ('훔친 자료: 진짜 10건', '훔친 자료: 진짜 3건 + 가짜 7건'),
        'mix_mid': (('고를 필요 없이', '전부 쓸 수 있음'),
                    ('진짜를 골라내는 데', '돈과 시간이 듦.', '사는 쪽도 믿지 못함')),
        'mix_end': ('값어치 높음', '값어치 떨어짐'),
        'mix_chip': ('진', '가'),
        'mix_legend': ('진짜 기록', '가짜 기록'),
        'bait_title': '미끼 기록으로 유출을 알아챕니다',
        'bait_sub': '미끼: 아무도 쓰지 않는 가짜 고객 기록. 누군가 건드리면 유출을 알게 됩니다.',
        'bait_steps': (
            ('미끼 심기', ('실제로는 없는', '가짜 고객 한 명을', '보관 위치마다', '심어 둡니다'),
             ('A 보관함: 미끼 1', 'B 보관함: 미끼 2')),
            ('자료가 새어 나감', ('누군가 자료를', '훔쳐 갑니다.', '미끼도 함께', '나갑니다'),
             ('B 보관함 자료 유출',)),
            ('미끼를 건드림', ('미끼 주소로', '메일을 보내거나', '미끼 링크를', '엽니다'),
             ('미끼 2에 메일 도착',)),
            ('알림', ('어느 보관 위치의', '자료가 샜는지', '알려 줍니다'),
             ('B 보관함에서 샜음',)),
        ),
        'bait_foot': '미끼 예: 김*유 · 010-****-1234 (실제로는 없는 사람)',
        'vault_title': '자료와 푸는 키를 서로 다른 곳에 둡니다',
        'vault_sub': '업무 서버는 금고에 한 건씩만 요청합니다. 금고는 그 한 건만 풀어 줍니다.',
        'vault_desc': '업무 서버가 따로 떨어진 금고에 한 건씩 요청하고, 금고가 자료 서버의 묶음을 읽어 '
                      '한 건만 풀어 주는 구조 그림. 침입자가 자료 서버의 묶음만 훔치면 풀 수 없고, '
                      '통째로 풀려면 조각을 가진 사람들이 모여야 한다.',
        'vault_app': ('업무 서버', ('고객 기록이', '필요할 때 금고에', '한 건씩 요청합니다')),
        'vault_core': ('금고 (따로 떨어진 곳)', '키는 여기에만 둡니다',
                       ('한 건씩만 풀어 줌', '속도 제한: 1분에 60건', '조회와 경보를 기록')),
        'vault_data': ('자료 서버', ('풀 수 없는 묶음:', '진짜와 가짜가', '섞인 숫자')),
        'vault_arrows': ('요청', '읽기'),
        'vault_all': ('통째로 풀기', '조각을 나눠 가진 사람들이 정해 둔 수만큼 모여야만 할 수 있습니다'),
        'vault_thief': ('침입자가 묶음만 훔치면', '풀 수 없음'),
        'vault_foot': '금고 서버까지 장악당하면 이 구조로도 막지 못합니다.',
        'honey_title': '경보 뒤에는 거절하지 않고 가짜를 내줍니다',
        'honey_sub': '속임 모드: 침입이 의심되는 요청에 그럴듯한 가짜 기록으로 답합니다.',
        'honey_desc': '네 단계 그림. 침입자가 조회하고, 가짜 행을 건드리면 뒤에서 경보가 남고, '
                      '그 뒤로는 거절 대신 그럴듯한 가짜가 계속 나가고, 가짜에 섞인 미끼가 '
                      '내 서비스로 다시 들어오면 누구에게 내준 것인지 알게 된다.',
        'honey_steps': (
            ('침입자가 조회', ('침입자가 업무', '서버를 통해 금고에', '기록을 한 건씩', '요청합니다'),
             ('한 건씩만 답함',)),
            ('가짜 행을 건드림', ('묶음에 섞어 둔', '가짜 행을 열면', '금고가 뒤에서', '경보를 남깁니다'),
             ('겉으로는 빈 응답',)),
            ('가짜를 계속 내줌', ('그 뒤로는 거절하지', '않고 그럴듯한 가짜', '기록을 요청마다',
                           '만들어 내줍니다'),
             ('진짜와 같은 모양',)),
            ('미끼가 돌아옴', ('가짜에 섞인 미끼가', '내 서비스로 다시', '들어오면 누구에게',
                         '내준 것인지 압니다'),
             ('어느 침입인지 확인',)),
        ),
        'honey_foot': '가짜 기록은 내 시스템 안에서만 내줍니다. 바깥에 퍼뜨리지 않습니다.',
    },
    'en': {
        'x_rate': 'Share of fake records in the stolen data',
        'profit_title': "More fake records, lower average profit for the thief",
        'profit_y': "Vertical: thief's profit (made-up units, not market prices)",
        'profit_mean': 'Average profit',
        'profit_band': 'Range holding 95% of the runs',
        'profit_even': 'Average profit falls below 0 at {p}% fake',
        'prob_title': 'More fake records, lower chance that the thief profits',
        'prob_y': 'Vertical: chance that the thief makes a profit (model estimate)',
        'prob_even': 'Break-even: {p}% fake',
        'auc_title': 'Can a classifier tell the fake sets apart?',
        'auc_key': ('A: two fake sets, both made with realistic ratios',
                    'B: a realistic set against a set made with even ratios'),
        'auc_coin': '0.5 = coin flip',
        'auc_x': 'Score (AUC): closer to 1 means easier to tell apart',
        'conditions': {'a_to_a': 'Train on A, test on A', 'b_to_b': 'Train on B, test on B',
                       'a_to_b': 'Train on A, test on B',
                       'variant_to_variant': 'Email number-tail removed: train and test'},
        'models': {'logistic': 'Logistic regression',
                   'hist_gradient_boosting': 'Histogram boosting'},
        'sido_title': 'Do the regions of the made records match the target?',
        'sido_sub': '{n} fake records counted by region',
        'sido_obs': 'Share in the made records',
        'sido_exp': 'Configured target share',
        'sido_goal': 'target',
        'sido_x': 'Share of all records',
        'mix_title': 'Mixing in fake records lowers the value of stolen data',
        'mix_rows': ('Without fake records', 'With fake records mixed in'),
        'mix_data': ('Stolen data: 10 real', 'Stolen data: 3 real + 7 fake'),
        'mix_mid': (('No sorting needed.', 'Every record is usable.'),
                    ('Sorting real from fake', 'costs money and time.',
                     'Buyers stop trusting it.')),
        'mix_end': ('High value', 'Value drops'),
        'mix_chip': ('R', 'F'),
        'mix_legend': ('Real record', 'Fake record'),
        'bait_title': 'Decoy records reveal a leak',
        'bait_sub': 'Decoy: a fake customer record nobody uses. A touch means the data leaked.',
        'bait_steps': (
            ('Plant a decoy', ('One fake customer', 'who does not exist', 'goes into each',
                               'storage place'),
             ('Store A: decoy 1', 'Store B: decoy 2')),
            ('Data leaks', ('Someone steals', 'the data. The decoy', 'leaves with it.'),
             ('Store B data leaks',)),
            ('Decoy is touched', ('Someone emails', 'the decoy address', 'or opens its link'),
             ('Mail hits decoy 2',)),
            ('Alert', ('You learn which', 'storage place', 'leaked'),
             ('Leak is in store B',)),
        ),
        'bait_foot': 'Decoy example: Kim *yu · 010-****-1234 (not a real person)',
        'vault_title': 'Data and the keys that open it are kept apart',
        'vault_sub': 'The app server asks for one row at a time. The vault opens only that row.',
        'vault_desc': 'Structure diagram: the app server asks a separate vault for one row at a '
                      'time, and the vault reads the bundle on the data server and opens only '
                      'that row. An intruder who steals only the bundle cannot open it. Opening '
                      'everything needs enough people who each hold a piece.',
        'vault_app': ('App server', ('Asks the vault', 'for one row', 'when it needs',
                                     'a customer record')),
        'vault_core': ('Vault (a separate place)', 'The keys stay only here',
                       ('Opens one row at a time', 'Rate limit: 60 per minute',
                        'Logs lookups and alarms')),
        'vault_data': ('Data server', ('A bundle that', 'cannot be opened:', 'real and fake rows',
                                       'mixed as numbers')),
        'vault_arrows': ('ask', 'read'),
        'vault_all': ('Open everything',
                      'Only when enough people who each hold a piece come together'),
        'vault_thief': ('Bundle stolen alone', 'Cannot open it'),
        'vault_foot': 'If the vault server itself is taken over, this structure does not stop '
                      'the theft.',
        'honey_title': 'After an alarm, the vault hands out fakes instead of refusing',
        'honey_sub': 'Deception mode: suspicious requests get plausible fake records.',
        'honey_desc': 'Four steps: an intruder queries, touching a fake row raises a silent '
                      'alarm, after that plausible fakes keep coming instead of refusals, and '
                      'when a decoy from those fakes re-enters your own service you learn who '
                      'received it.',
        'honey_steps': (
            ('Intruder queries', ('An intruder asks', 'the vault for', 'records through',
                                  'the app server'),
             ('One row per answer',)),
            ('Fake row touched', ('Opening a fake row', 'mixed into the', 'bundle raises a',
                                  'silent alarm'),
             ('Reply looks empty',)),
            ('Fakes keep coming', ('After that it does', 'not refuse. It makes',
                                   'a plausible fake', 'for every request'),
             ('Same shape as real',)),
            ('Decoy comes back', ('If a decoy from the', 'fakes returns to', 'your service, you',
                                  'learn who got it'),
             ('Intrusion named',)),
        ),
        'honey_foot': 'Fake records are served only inside your own system, never spread outside.',
    },
}
SIDO_EN = {
    '서울특별시': 'Seoul', '부산광역시': 'Busan', '대구광역시': 'Daegu', '인천광역시': 'Incheon',
    '광주광역시': 'Gwangju', '대전광역시': 'Daejeon', '울산광역시': 'Ulsan',
    '세종특별자치시': 'Sejong', '경기도': 'Gyeonggi', '강원특별자치도': 'Gangwon',
    '충청북도': 'Chungbuk', '충청남도': 'Chungnam', '전북특별자치도': 'Jeonbuk',
    '전라남도': 'Jeonnam', '경상북도': 'Gyeongbuk', '경상남도': 'Gyeongnam',
    '제주특별자치도': 'Jeju',
}


def text_width(value, size, bold=False):
    # 글자 폭 어림값(한글 1em, 그 밖 0.6em). 실제 글꼴 측정이 필요해지면 바꾼다.
    units = sum(1.0 if ord(c) > 0x2E7F else 0.33 if c == ' ' else 0.6 for c in value)
    return units * size * (1.05 if bold else 1.0)


def n(value):
    return f'{value:.1f}'


class Svg:
    """글자가 그림 밖으로 나가거나 서로 겹치면 바로 오류를 낸다."""

    def __init__(self, height, title, desc=None):
        self.w, self.h, self.boxes = W, height, []
        self.parts = [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {height}" width="{W}" '
            f'height="{height}" role="img" aria-label={quoteattr(title)} font-family="{FONT}">',
            f'<title>{escape(title)}</title>',
            *([f'<desc>{escape(desc)}</desc>'] if desc else []),
            f'<rect x="0.5" y="0.5" width="{W - 1}" height="{height - 1}" rx="8" fill="{BG}" '
            f'stroke="{GRID}"/>',
        ]
        self.text(20, 32, title, size=17, bold=True)

    def add(self, markup):
        self.parts.append(markup)

    def line(self, x1, y1, x2, y2, stroke=GRID, width=1, dash=None):
        extra = f' stroke-dasharray="{dash}"' if dash else ''
        self.add(f'<line x1="{n(x1)}" y1="{n(y1)}" x2="{n(x2)}" y2="{n(y2)}" stroke="{stroke}" '
                 f'stroke-width="{width}"{extra}/>')

    def rect(self, x, y, w, h, fill=BG, stroke='none', width=1, dash=None, rx=0):
        extra = f' stroke-dasharray="{dash}"' if dash else ''
        self.add(f'<rect x="{n(x)}" y="{n(y)}" width="{n(w)}" height="{n(h)}" rx="{rx}" '
                 f'fill="{fill}" stroke="{stroke}" stroke-width="{width}"{extra}/>')

    def text(self, x, y, value, size=13, anchor='start', fill=INK, bold=False, maxw=None):
        width = text_width(value, size, bold)
        left = x - {'start': 0, 'middle': width / 2, 'end': width}[anchor]
        box = (left, y - size, left + width, y + size * 0.25)
        if size < 13 or left < 6 or box[2] > self.w - 6 or box[1] < 2 or box[3] > self.h - 4:
            raise ValueError(f'글자가 작거나 그림 밖으로 나감: {value!r}')
        if maxw and width > maxw:
            raise ValueError(f'글자가 상자보다 넓음: {value!r}')
        for other in self.boxes:
            if box[0] < other[2] and other[0] < box[2] and box[1] < other[3] and other[1] < box[3]:
                raise ValueError(f'글자가 겹침: {value!r} / {other[4]!r}')
        self.boxes.append((*box, value))
        weight = ' font-weight="700"' if bold else ''
        self.add(f'<text x="{n(x)}" y="{n(y)}" font-size="{size}" text-anchor="{anchor}" '
                 f'fill="{fill}"{weight}>{escape(value)}</text>')

    def lines(self, cx, y, values, maxw, size=13, step=19, bold=False, fill=INK):
        for index, value in enumerate(values):
            self.text(cx, y + index * step, value, size=size, anchor='middle', bold=bold,
                      fill=fill, maxw=maxw)

    def arrow(self, x1, y, x2):
        self.line(x1 + 4, y, x2 - 10, y, stroke=MUTED, width=2)
        self.add(f'<polygon points="{n(x2 - 12)},{n(y - 6)} {n(x2 - 2)},{n(y)} '
                 f'{n(x2 - 12)},{n(y + 6)}" fill="{MUTED}"/>')

    def legend(self, y, items):
        """items: (종류, 글). 종류는 line·dash·band·bar·tick."""
        x = 20
        for kind, label in items:
            if kind == 'band':
                self.rect(x, y - 11, 28, 12, fill=PALE)
            elif kind == 'bar':
                self.rect(x, y - 11, 28, 12, fill=BLUE)
            elif kind == 'tick':
                self.line(x + 14, y - 13, x + 14, y + 3, stroke=INK, width=3)
            else:
                self.line(x, y - 5, x + 28, y - 5, stroke=RED if kind == 'dash' else BLUE,
                          width=2.5, dash='6 4' if kind == 'dash' else None)
            self.text(x + 34, y, label)
            x += 34 + text_width(label, 13) + 22

    def render(self):
        return '\n'.join(self.parts + ['</svg>']) + '\n'


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def rate_frame(t, height, title, caption, low, high, ticks, label):
    """가로축이 가짜 비율(0~100%)인 그래프 틀."""
    svg = Svg(height, title)
    left, right, top, bottom = 84, 692, 80, 340
    x = lambda rate: left + rate * (right - left)
    y = lambda value: bottom - (value - low) / (high - low) * (bottom - top)
    svg.text(20, 58, caption, fill=MUTED)
    for tick in ticks:
        svg.line(left, y(tick), right, y(tick), stroke=INK if tick == 0 else GRID,
                 width=1.5 if tick == 0 else 1)
        svg.text(left - 8, y(tick) + 4.5, label(tick), anchor='end', fill=MUTED)
    for step in range(0, 101, 20):
        svg.line(x(step / 100), bottom, x(step / 100), bottom + 5, stroke=MUTED)
        svg.text(x(step / 100), bottom + 22, f'{step}%', anchor='middle', fill=MUTED)
    svg.text((left + right) / 2, bottom + 46, t['x_rate'], anchor='middle')
    return svg, x, y, top, bottom


def path(points):
    return ' '.join(f'{"M" if i == 0 else "L"}{n(px)},{n(py)}' for i, (px, py) in enumerate(points))


def sweep_rows(simulation, *keys):
    rows = simulation.get('sweep') if isinstance(simulation, dict) else None
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict) and number(row.get('rate'))
            and all(number(row.get(key)) for key in keys)]


def break_even(simulation):
    rate = simulation.get('break_even_rate')
    return rate if number(rate) and 0 <= rate <= 1 else None


def profit_chart(simulation, t):
    rows = [row for row in sweep_rows(simulation, 'mean')
            if isinstance(row.get('interval_95'), list) and len(row['interval_95']) == 2
            and all(number(v) for v in row['interval_95'])]
    if len(rows) < 2:
        return None
    step = 10000
    low = math.floor(min(0, *(row['interval_95'][0] for row in rows)) / step) * step
    high = math.ceil(max(0, *(row['interval_95'][1] for row in rows)) / step) * step
    ticks = range(low, high + 1, step)
    svg, x, y, top, bottom = rate_frame(t, 442, t['profit_title'], t['profit_y'], low, high,
                                         ticks, lambda v: f'{v:,}')
    upper = [(x(row['rate']), y(row['interval_95'][1])) for row in rows]
    lower = [(x(row['rate']), y(row['interval_95'][0])) for row in reversed(rows)]
    svg.add(f'<path d="{path(upper + lower)} Z" fill="{PALE}" fill-opacity="0.75"/>')
    svg.line(x(0), y(0), x(1), y(0), stroke=INK, width=1.5)
    svg.add(f'<path d="{path([(x(r["rate"]), y(r["mean"])) for r in rows])}" fill="none" '
            f'stroke="{BLUE}" stroke-width="2.5"/>')
    even = break_even(simulation)
    if even is not None:
        svg.line(x(even), top, x(even), bottom, stroke=RED, width=2, dash='6 4')
        svg.text(x(even) - 8, top + 16, t['profit_even'].format(p=f'{even * 100:.1f}'),
                 anchor='end', fill=RED, bold=True)
    svg.legend(424, [('line', t['profit_mean']), ('band', t['profit_band'])])
    return svg.render()


def probability_chart(simulation, t):
    rows = sweep_rows(simulation, 'probability_positive')
    if len(rows) < 2:
        return None
    svg, x, y, top, bottom = rate_frame(t, 404, t['prob_title'], t['prob_y'], 0, 1,
                                         (0, 0.25, 0.5, 0.75, 1), lambda v: f'{v * 100:.0f}%')
    svg.add(f'<path d="{path([(x(r["rate"]), y(r["probability_positive"])) for r in rows])}" '
            f'fill="none" stroke="{BLUE}" stroke-width="2.5"/>')
    even = break_even(simulation)
    if even is not None:
        svg.line(x(even), top, x(even), bottom, stroke=RED, width=2, dash='6 4')
        svg.text(x(even) + 8, top + 16, t['prob_even'].format(p=f'{even * 100:.1f}'),
                 fill=RED, bold=True)
    return svg.render()


def auc_chart(distinguish, t):
    scores = distinguish.get('scores') if isinstance(distinguish, dict) else None
    groups = [(condition, [(model, score['auc']) for model, score in models.items()
                           if isinstance(score, dict) and number(score.get('auc'))])
              for condition, models in (scores.items() if isinstance(scores, dict) else ())
              if isinstance(models, dict)]
    groups = [(condition, bars) for condition, bars in groups if bars]
    if not groups:
        return None
    left, right, top = 190, 640, 122
    bottom = top + sum(26 + 24 * len(bars) + 10 for _, bars in groups)
    svg = Svg(bottom + 62, t['auc_title'])
    x = lambda value: left + min(max(value, 0), 1) * (right - left)
    svg.text(20, 58, t['auc_key'][0], fill=MUTED)
    svg.text(20, 78, t['auc_key'][1], fill=MUTED)
    svg.text(x(0.5), top - 12, t['auc_coin'], anchor='middle', fill=RED, bold=True)
    for tick in (0, 0.25, 0.5, 0.75, 1):
        svg.line(x(tick), top, x(tick), bottom + 5, stroke=GRID)
        svg.text(x(tick), bottom + 22, f'{tick:g}', anchor='middle', fill=MUTED)
    row = top
    for condition, bars in groups:
        svg.text(20, row + 18, t['conditions'].get(condition, condition), bold=True)
        row += 26
        for index, (model, auc) in enumerate(bars):
            svg.rect(left, row + 2, x(auc) - left, 18, fill=BLUE if index % 2 == 0 else PALE,
                     stroke=BLUE)
            svg.text(left - 10, row + 16, t['models'].get(model, model), anchor='end')
            svg.text(x(auc) + 8, row + 16, f'{auc:.2f}')
            row += 24
        row += 10
    svg.line(x(0.5), top - 4, x(0.5), bottom + 5, stroke=RED, width=2, dash='6 4')
    svg.text((left + right) / 2, bottom + 46, t['auc_x'], anchor='middle')
    return svg.render()


def sido_chart(validation, t, lang):
    try:
        groups = validation['chi_square']['sido']['groups']
    except (KeyError, TypeError):
        return None
    groups = [g for g in groups if isinstance(g, dict) and number(g.get('observed'))
              and number(g.get('expected'))] if isinstance(groups, list) else []
    total = sum(g['observed'] for g in groups)
    target = sum(g['expected'] for g in groups)
    if not groups or total <= 0 or target <= 0:
        return None
    shares = [(str(g.get('group')), g['observed'] / total, g['expected'] / target) for g in groups]
    limit = math.ceil(max(max(o, e) for _, o, e in shares) * 20) / 20
    left, right, top = 150, 500, 112
    bottom = top + 22 * len(shares)
    svg = Svg(bottom + 62, t['sido_title'])
    x = lambda share: left + share / limit * (right - left)
    svg.text(20, 58, t['sido_sub'].format(n=f'{total:,}'), fill=MUTED)
    svg.legend(86, [('bar', t['sido_obs']), ('tick', t['sido_exp'])])
    for step in range(0, round(limit * 100) + 1, 5):
        svg.line(x(step / 100), top, x(step / 100), bottom + 5, stroke=GRID)
        svg.text(x(step / 100), bottom + 22, f'{step}%', anchor='middle', fill=MUTED)
    for index, (name, observed, expected) in enumerate(shares):
        row = top + 22 * index
        svg.text(left - 10, row + 16, SIDO_EN.get(name, name) if lang == 'en' else name,
                 anchor='end')
        svg.rect(left, row + 5, x(observed) - left, 13, fill=BLUE)
        svg.line(x(expected), row + 2, x(expected), row + 21, stroke=INK, width=3)
        svg.text(right + 14, row + 16,
                 f'{observed * 100:.2f}% ({t["sido_goal"]} {expected * 100:.2f}%)')
    svg.text((left + right) / 2, bottom + 46, t['sido_x'], anchor='middle')
    return svg.render()


def mix_diagram(t):
    svg = Svg(366, t['mix_title'])
    real_at = (range(10), (1, 5, 8))
    for index in range(2):
        top = 76 + index * 142
        svg.text(20, top - 10, t['mix_rows'][index], size=14, bold=True)
        svg.rect(20, top, 220, 100, stroke=GRID, width=1.5, rx=6)
        svg.text(130, top + 22, t['mix_data'][index], anchor='middle', maxw=204)
        for chip in range(10):
            cx, cy = 43 + (chip % 5) * 36, top + 34 + (chip // 5) * 31
            real = chip in real_at[index]
            svg.rect(cx, cy, 30, 25, fill=BLUE if real else BG, stroke=BLUE if real else ORANGE,
                     width=1.5, dash=None if real else '4 3', rx=4)
            svg.add(f'<text x="{n(cx + 15)}" y="{n(cy + 17.5)}" font-size="13" '
                    f'text-anchor="middle" font-weight="700" fill="{BG if real else ORANGE}">'
                    f'{escape(t["mix_chip"][0 if real else 1])}</text>')
        svg.arrow(240, top + 50, 275)
        svg.rect(275, top, 215, 100, stroke=GRID, width=1.5, rx=6)
        middle = t['mix_mid'][index]
        svg.lines(382.5, top + 55 - 9.5 * (len(middle) - 1), middle, maxw=199)
        svg.arrow(490, top + 50, 525)
        svg.rect(525, top, 175, 100, stroke=INK if index else GRID, width=2.5 if index else 1.5,
                 rx=6)
        svg.text(612.5, top + 56, t['mix_end'][index], size=16, anchor='middle', bold=True,
                 maxw=159)
    svg.rect(20, 331, 30, 20, fill=BLUE, stroke=BLUE, width=1.5, rx=4)
    svg.text(58, 346, t['mix_legend'][0])
    offset = 58 + text_width(t['mix_legend'][0], 13) + 24
    svg.rect(offset, 331, 30, 20, stroke=ORANGE, width=1.5, dash='4 3', rx=4)
    svg.text(offset + 38, 346, t['mix_legend'][1])
    return svg.render()


def vault_diagram(t):
    svg = Svg(380, t['vault_title'], t['vault_desc'])
    svg.text(20, 58, t['vault_sub'], fill=MUTED)
    top, height, row = 76, 170, 270
    for left, width, (head, body) in ((20, 160, t['vault_app']), (540, 160, t['vault_data'])):
        svg.rect(left, top, width, height, stroke=GRID, width=1.5, rx=6)
        svg.text(left + width / 2, top + 28, head, size=14, anchor='middle', bold=True,
                 maxw=width - 16)
        svg.lines(left + width / 2, top + 56, body, maxw=width - 16)
    svg.rect(548, top + 132, 144, 26, fill='#fff8c5', stroke=ORANGE, dash='4 3', rx=4)
    svg.text(620, top + 150, '4 1 9 0 7 2 5 3', anchor='middle', maxw=132)
    head, body, chips = t['vault_core']
    svg.rect(240, top, 240, height, stroke=INK, width=2.5, rx=6)
    svg.text(360, top + 28, head, size=14, anchor='middle', bold=True, maxw=224)
    svg.text(360, top + 52, body, anchor='middle', fill=MUTED, maxw=224)
    for index, chip in enumerate(chips):
        y = top + 66 + index * 32
        svg.rect(252, y, 216, 26, fill=PALE, stroke=BLUE, rx=4)
        svg.text(360, y + 18, chip, anchor='middle', maxw=204)
    for x, label in zip((180, 480), t['vault_arrows']):
        svg.text(x + 30, top + 74, label, anchor='middle', fill=MUTED, maxw=52)
        svg.arrow(x, top + 85, x + 60)
    # 통째로 풀기: 조각을 가진 사람들 → 금고
    svg.line(360, top + height + 12, 360, row, stroke=MUTED, width=2)
    svg.add(f'<polygon points="354.0,{n(top + height + 14)} 360.0,{n(top + height + 3)} '
            f'366.0,{n(top + height + 14)}" fill="{MUTED}"/>')
    svg.rect(20, row, 460, 64, stroke=GRID, width=1.5, rx=6)
    svg.text(250, row + 26, t['vault_all'][0], size=14, anchor='middle', bold=True, maxw=444)
    svg.text(250, row + 48, t['vault_all'][1], anchor='middle', maxw=444)
    # 침입자가 자료 서버의 묶음만 훔친 경우
    svg.line(620, top + height, 620, row, stroke=RED, width=2, dash='6 4')
    svg.rect(540, row, 160, 64, stroke=RED, width=2, dash='6 4', rx=6)
    svg.text(620, row + 25, t['vault_thief'][0], anchor='middle', fill=RED, maxw=148)
    svg.text(620, row + 50, t['vault_thief'][1], size=16, anchor='middle', fill=RED, bold=True,
             maxw=148)
    svg.text(20, 362, t['vault_foot'])
    return svg.render()


def steps_diagram(t, key):
    """네 단계 흐름 그림. key는 'bait' 또는 'honey'."""
    steps = t[key + '_steps']
    svg = Svg(366, t[key + '_title'], t.get(key + '_desc'))
    svg.text(20, 58, t[key + '_sub'], fill=MUTED)
    width, gap, top, height = 160, 18, 76, 236
    for index, (head, body, notes) in enumerate(steps):
        left = 13 + index * (width + gap)
        center = left + width / 2
        last = index == len(steps) - 1
        svg.rect(left, top, width, height, stroke=INK if last else GRID,
                 width=2.5 if last else 1.5, rx=6)
        svg.add(f'<circle cx="{n(center)}" cy="{n(top + 24)}" r="13" fill="{BLUE}"/>')
        svg.add(f'<text x="{n(center)}" y="{n(top + 29)}" font-size="14" text-anchor="middle" '
                f'font-weight="700" fill="{BG}">{index + 1}</text>')
        svg.text(center, top + 60, head, size=14, anchor='middle', bold=True, maxw=width - 12)
        svg.lines(center, top + 84, body, maxw=width - 12)
        for row, note in enumerate(notes):
            y = top + height - 34 - (len(notes) - 1 - row) * 32
            svg.rect(left + 8, y, width - 16, 26, fill='#fff8c5', stroke=ORANGE, dash='4 3', rx=4)
            svg.text(center, y + 18, note, anchor='middle', maxw=width - 22)
        if not last:
            svg.add(f'<polygon points="{n(left + width + 4)},{n(top + 108)} '
                    f'{n(left + width + gap - 3)},{n(top + 118)} '
                    f'{n(left + width + 4)},{n(top + 128)}" fill="{MUTED}"/>')
    svg.text(20, 342, t[key + '_foot'])
    return svg.render()


def load(path_):
    try:
        return json.loads(path_.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def build(results=ROOT / 'results', out=ROOT / 'docs/img'):
    """그림을 만들고 (만든 파일 이름, 건너뛴 그래프 이름)을 돌려준다."""
    results, out = Path(results), Path(out)
    simulation, distinguish, validation = (load(results / f'{name}.json')
                                           for name in ('simulation', 'distinguish', 'validation'))
    made, skipped = [], []
    out.mkdir(parents=True, exist_ok=True)
    for lang, suffix in (('ko', '.svg'), ('en', '.en.svg')):
        t = T[lang]
        charts = {
            'principle-mix': mix_diagram(t),
            'principle-decoy': steps_diagram(t, 'bait'),
            'principle-vault': vault_diagram(t),
            'principle-honey-mode': steps_diagram(t, 'honey'),
            'effect-profit': profit_chart(simulation, t),
            'effect-probability': probability_chart(simulation, t),
            'effect-distinguish': auc_chart(distinguish, t),
            'effect-regions': sido_chart(validation, t, lang),
        }
        for name, markup in charts.items():
            if markup is None:
                skipped.append(name + suffix)
                continue
            (out / (name + suffix)).write_text(markup, encoding='utf-8', newline='\n')
            made.append(name + suffix)
    return made, skipped


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='README용 SVG 그림을 만듭니다.')
    parser.add_argument('--results', type=Path, default=ROOT / 'results')
    parser.add_argument('--out', type=Path, default=ROOT / 'docs/img')
    args = parser.parse_args()
    made, skipped = build(args.results, args.out)
    print(f'만든 그림 {len(made)}개: {args.out}')
    if skipped:
        print('값이 없어 건너뜀: ' + ', '.join(skipped))
