# Project MUD

**한국어** | [English](README.en.md)

**새어 나간 개인정보의 값어치를 떨어뜨리는 공개 도구입니다.**

해커가 고객 정보를 훔쳐 가는 이유는 돈이 되기 때문입니다.
Project MUD는 두 가지 방법으로 그 값어치를 떨어뜨립니다.

1. **섞기** — 진짜처럼 보이는 가짜 고객 기록을 만들어 내 시스템에 섞어 둡니다. 훔친 자료의 상당수가 가짜면, 도둑은 진짜를 가려내는 데 돈과 시간을 써야 하고 사 가는 쪽도 믿지 못합니다.
2. **알아채기** — 가짜 기록마다 미끼를 심어 둡니다. 누군가 그 기록의 주소로 메일을 보내거나 링크를 열면, 어디에 둔 자료가 언제 새어 나갔는지 알 수 있습니다. 도둑이 미끼를 쓰지 않으면 알림도 오지 않습니다.

> **미끼**는 아무도 쓰지 않는 가짜 기록을 심어 두고, 누군가 건드리면 유출을 알게 되는 장치입니다.

<img src="docs/img/principle-mix.svg" alt="가짜를 섞지 않으면 훔친 자료 10건을 전부 쓸 수 있어 값어치가 높고, 진짜 3건에 가짜 7건을 섞어 두면 진짜를 골라내는 데 돈과 시간이 들어 값어치가 떨어진다는 그림" width="720">

훔친 자료에 가짜가 많이 섞여 있으면, 도둑은 쓸 만한 기록을 골라내는 데 돈과 시간을 써야 합니다. 그만큼 훔친 자료의 값어치가 떨어집니다.

<img src="docs/img/principle-decoy.svg" alt="미끼 심기, 자료 유출, 누군가 미끼를 건드림, 어느 보관 위치에서 샜는지 알림으로 이어지는 네 단계 그림" width="720">

보관 위치마다 다른 미끼를 심어 둡니다. 누군가 미끼 주소로 메일을 보내거나 미끼 링크를 열면, 어느 보관 위치의 자료가 샜는지 알 수 있습니다.

```mermaid
flowchart LR
    subgraph 내시스템["내 회사 시스템"]
        A[진짜 고객 기록]
        B[가짜 기록 + 미끼]
    end
    G[Project MUD<br>가짜 기록 생성기] -->|섞어 둠| B
    A & B -->|유출| T[훔친 자료]
    T -->|가짜가 섞여 값어치 하락| X[팔기 어려움]
    T -->|미끼를 건드림| D[감지 알림]
    D --> R[사건 정리 · 신고 자료]
```

이 저장소에는 실제 개인정보가 한 건도 없습니다. 모든 기록은 무작위로 만든 가상 인물입니다.

## 무엇이 들어 있나

| 기능 | 하는 일 | 자세한 안내 |
| --- | --- | --- |
| 가짜 기록 생성 | 한국 고객 DB처럼 보이는 가상 인물 기록을 1초에 10만 건 넘게 만듭니다(측정한 PC 기준). | [자료 형식](docs/DATA_FORMAT.md) |
| 검사 | 만든 기록의 형식, 값끼리의 일치, 중복, 분포를 확인합니다. | [명령](#명령) |
| 효과 계산 | 훔친 자료에 가짜가 얼마나 섞여야 도둑의 평균 이익이 0 아래로 내려가는지 가정값으로 계산합니다. | [효과를 어떻게 재나](#효과를-어떻게-재나) |
| 미끼 주소 | 아무도 쓸 일이 없는 주소를 만들어 두고, 열리면 기록합니다. | [미끼 주소 안내](docs/HONEYTOKEN.md) |
| 미끼 기록 | 가짜 인물마다 미끼를 연결해 "어디에 심은 자료가 샜는지" 찾습니다. | [미끼 기록 안내](docs/CANARY.md) |
| 가짜 `.env` 키 | 설정 파일에 가짜 키를 심어 두면, 훔친 키로 들어온 사람에게 가짜 기록만 주고 경보를 남깁니다. | [안내](docs/ENV_DECOY.md) |
| 기업 연동 API | 회사 시스템이 미끼를 받아 가고, 감지 알림과 신고 자료를 받습니다. | [API 안내](docs/API.md), [사건 대응](docs/INCIDENT.md) |
| 대시보드 | 측정 결과와 보안 공지를 한 화면에 보여 줍니다. | [대시보드](#대시보드) |
| 관리자 화면 | 내 컴퓨터에서만 열리는 화면으로 작업을 실행합니다. | [관리자 화면 안내](docs/ADMIN.md) |

## 브라우저에서 써 보기

설치 없이 <https://project-mud-kr.github.io/project-mud/>에서 샘플 20건과 미끼 체험을 해 볼 수 있습니다.
계산은 전부 내 브라우저 안에서 하고, 어디로도 자료를 보내지 않습니다.
이 화면에서 만든 자료에는 누구나 확인할 수 있는 출처 표식이 들어갑니다. 실제 방어용 자료는 아래의 명령 도구로 만듭니다.

## 개인정보 말고 다른 자료

설정 파일 하나로 다른 분야의 가짜 자료도 만들고 미끼 행을 심을 수 있습니다.
예시로 반도체 식각 공정 조건과 산업 설비 계측값을 넣어 두었습니다. 값은 전부 지어낸 것입니다.
쓰는 법은 [docs/PROFILES.md](docs/PROFILES.md)에 있습니다.

## AI 도구에서 쓰기

Claude 같은 AI 도구에 이 프로젝트를 연결하면 "시험용 가짜 고객 자료 1,000건 만들어 줘", "이 표에 미끼 행을 심어 줘"처럼 말로 시킬 수 있습니다.
연결 통로(MCP 서버)와 안내 파일(스킬)을 넣어 두었습니다. 비밀키는 AI의 답에 나오지 않고, 파일은 정해 둔 폴더 안에서만 읽고 씁니다.
연결 방법은 [docs/AI_TOOLS.md](docs/AI_TOOLS.md)에 있습니다.

## 키를 훔쳐도 소용없게 보관하기 (시범)

자료를 가려내는 키가 자료와 함께 털리면 가짜를 섞은 효과가 사라집니다. 그래서 키에도 가짜를 섞고, 푸는 능력을 자료와 떼어 놓는 시범 기능을 넣었습니다. 침입은 일어난다고 보고, 훔쳐 간 뒤에도 쓸 수 없게 만드는 것이 목표입니다.

| 방식 | 하는 일 | 문서 |
| --- | --- | --- |
| 미끼 키 | 키를 여러 개 만듭니다. 어느 키로 걸러 내도 그럴듯한 고객 명단이 나오고, 미끼 키의 명단을 쓰면 알림이 울립니다. | [docs/KEYMIX.md](docs/KEYMIX.md) |
| 조합 키 | 암호 문구가 틀려도 오류 없이 그럴듯한 명단이 나옵니다. 가짜 명단을 저장하지 않으므로 보관 크기가 늘지 않습니다. | [docs/COMBOKEY.md](docs/COMBOKEY.md) |
| 확인기 | 도둑이 훔친 명단을 서비스에 넣어 맞춰 보면, 미끼 값이 들어오는 순간 경보가 울립니다. 키가 10개면 첫 시도에 들킬 확률이 90%입니다. | [docs/HONEYCHECK.md](docs/HONEYCHECK.md) |
| 금고 | 자료 서버에는 풀 수 없는 묶음만 두고, 따로 떨어진 금고가 한 건씩만 풀어 줍니다. 침입이 의심되면 거절하지 않고 그럴듯한 가짜를 끝없이 내줍니다. | [docs/VAULT.md](docs/VAULT.md) |
| 문지기 | 계정마다 진짜 비밀번호와 가짜 비밀번호를 섞어 저장합니다. 누군가 가짜 비밀번호로 들어오면 비밀번호 저장소가 털렸다는 신호이므로, 그럴듯한 가짜 계정으로 들여보내고 경보를 울립니다. 그냥 여러 번 틀린 접속은 보통처럼 잠급니다. | [docs/GATE.md](docs/GATE.md) |

<img src="docs/img/principle-vault.svg" alt="업무 서버가 따로 떨어진 금고에 한 건씩 요청하고, 금고가 자료 서버의 묶음에서 그 한 건만 풀어 주는 구조 그림. 침입자가 자료 서버의 묶음만 훔치면 풀 수 없고, 통째로 풀려면 조각을 가진 사람들이 모여야 한다." width="720">

자료 서버에는 풀 수 없는 묶음만 두고, 따로 떨어진 금고가 키를 가지고 한 건씩만 풀어 줍니다. 금고 서버까지 장악당하면 막지 못합니다.

<img src="docs/img/principle-honey-mode.svg" alt="침입자가 조회하고, 가짜 행을 건드리면 뒤에서 경보가 남고, 그 뒤로는 거절 대신 그럴듯한 가짜가 계속 나가고, 가짜에 섞인 미끼가 내 서비스로 다시 들어오면 누구에게 내준 것인지 알게 되는 네 단계 그림" width="720">

금고는 침입이 의심되면 거절하지 않고 그럴듯한 가짜를 내주며, 그 가짜에 섞인 미끼가 내 서비스로 다시 들어오면 누구에게 내준 것인지 알려 줍니다.

두 방식 모두 알려진 연구(chaffing and winnowing, honeywords, honey encryption)의 원리를 고객 명단 표에 옮긴 시범 구현입니다. 도둑이 다른 유출 자료와 맞춰 보면 진짜를 골라낼 수 있다는 한계가 있고, 암호화를 대신하지 않습니다.

## 구조

```mermaid
flowchart TB
    subgraph PC["내 컴퓨터 (비공개)"]
        GEN[생성기<br>mud generate] --> DATA[(data/<br>만든 기록)]
        DATA --> VAL[검사<br>mud validate]
        GEN --> CAN[미끼 기록<br>mud canary]
        CAN --> LEDGER[(data/<br>미끼 대장)]
        VAL & SIM[효과 계산<br>mud simulate] & DIS[구별 시험<br>mud distinguish] --> RES[(results/<br>집계 숫자만)]
        ADMIN[관리자 화면<br>127.0.0.1 전용]
    end
    subgraph SRV["공개 서버"]
        WEB[대시보드 /]
        TOK[미끼 주소 /t/...]
        API[기업 API /api/v1<br>켤 때만 열림]
    end
    RES -->|집계 파일만 전송| WEB
    TOK -->|감지 기록| DB[(감지 DB<br>접속 주소는 기본으로 저장 안 함)]
    API --> DB
```

- **만든 기록은 내 컴퓨터를 떠나지 않습니다.** `data/` 폴더는 저장소에도, 공개 서버에도 올라가지 않습니다.
- 공개 서버에는 건수·비율 같은 **집계 숫자**(`results/*.json`)만 갑니다.
- 관리자 화면은 내 컴퓨터(127.0.0.1)에서만 열립니다. 공개 서버의 `/admin` 주소는 없습니다.

## 빠른 시작

Python 3.12가 필요합니다.

```sh
git clone https://github.com/project-mud-kr/project-mud.git
cd project-mud
python -m venv .venv
# 윈도우: .venv\Scripts\activate    맥·리눅스: source .venv/bin/activate
pip install -r requirements.txt httpx
```

가짜 기록 10만 건을 만들고 검사합니다.

```sh
python -m mud generate --dataset sample --rows 100000
python -m mud validate --dataset sample
```

만든 파일은 `data/sample/` 폴더에 Parquet 형식으로 생깁니다. 엑셀로 열 수 있는 CSV가 필요하면 `--format csv`를 붙입니다.

이메일은 기본값으로 `아이디@example.com`을 씁니다. `@` 앞부분이 서비스 로그인에 쓸 수 있는 아이디입니다. 운영하는 서비스의 도메인을 쓰려면 `configs/distributions.json`의 최상위에 `"service_domain": "mail.example"`을 넣거나 아래처럼 실행합니다.

```sh
python -m mud.generator --dataset service-sample --service-domain mail.example
```

이전 도메인 분포가 필요한 시험에서는 `--public-mail-share` 또는 설정 파일의 `public_mail_share`에 `0`부터 `1`까지의 값을 줍니다. 기본값 `0`은 서비스 도메인만 쓰고 `1`은 이전 분포를 그대로 씁니다. `realistic`의 이전 분포는 `email_domains`, `marked`의 이전 분포는 예약된 예시 도메인 표인 `domains`를 따릅니다. MCP의 `generate_records`에서도 `service_domain`과 `public_mail_share`를 지정할 수 있습니다.

같은 시드와 설정으로 생성 파일을 다시 만들어 대조할 수 있습니다. `realistic` 전화번호는 기본으로 국내 010 이동전화 배정 범위 밖의 국번(`010-1XXX-XXXX`)을 씁니다. 이전 대역으로 만든 자료를 재현하거나 이어 쓸 때는 `--phone-block legacy`를 지정합니다. 숫자로만 된 계좌번호는 실제 계좌와 겹칠 수 있습니다. [파일 대조 명령과 번호 사용 범위](SECURITY.md)를 참고하세요.

지어낸 시도·시군구·국번·식별번호 체계로 시험하려면 `--world configs/worlds/fictional_a.json`을 생성·검증 명령에 함께 붙입니다. 가상 세계의 구성과 측정 결과는 [docs/WORLDS.md](docs/WORLDS.md)에 있습니다.

## 만들어지는 기록의 모양

| 이름 | 성별 | 생년월일 | 가린 번호 | 지역 | 전화 | 이메일 | 계좌 | 비밀번호 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 김*유 | 남 | 1951-01-30 | `510130-1******` | 인천광역시 연수구 | `010-****-4050` | `don***@example.com` | `019***-**-****58` | `dj********` |
| 진*재 | 남 | 1979-11-05 | `791105-1******` | 경기도 성남시 | `010-****-2821` | `yoo***@example.com` | `781-**-****32` | `my******` |
| 임*효 | 남 | 2002-05-27 | `020527-3******` | 충청남도 공주시 | `010-****-1022` | `doh***@example.com` | `004*-***-***80` | `02****` |
| 차*기 | 여 | 1985-04-09 | `850409-2******` | 충청남도 천안시 | `010-****-7324` | `yek***@example.com` | `111***-**-****43` | `my******` |

이 밖에 직업군, 가구원 수, 주문 횟수, 최근 주문 분류 칸이 있습니다.

비밀번호는 사람이 흔히 짓는 쉬운 모양으로 만듭니다(한글 낱말을 영문 자판으로 친 것 + 숫자, 생일, 전화 끝자리 등). 실제 유출된 비밀번호 목록은 쓰지 않습니다.

- 위 표는 생성기가 실제로 만든 값의 **일부를 `*`로 가린 것**입니다. 가리지 않은 값이 실제로 쓰이는 번호·주소와 우연히 같을 수 있기 때문입니다.
- 이름과 생년월일은 무작위로 만든 값입니다. 흔한 이름은 실제 사람과 같을 수 있어 이름도 한 글자를 가렸습니다.
- 주민등록번호는 만들지 않습니다. `가린 번호` 칸은 생년월일과 성별 숫자만 있고 뒤 6자리는 항상 `*`입니다.
- 형식만 보고 가짜를 골라낼 수 없도록 `TEST` 같은 표식을 넣지 않습니다. 표식이 필요한 교육·시험용에는 `--style marked`를 씁니다.
- 한 사람 안에서 값이 서로 맞습니다(나이와 생일, 시도와 시군구, 이메일 속 숫자와 생일).

칸별 설명은 [자료 형식](docs/DATA_FORMAT.md)에 있습니다.

## 어떻게 쓰나

### 1. 내 시스템에 가짜 기록 섞어 두기

```mermaid
sequenceDiagram
    participant 나 as 운영자
    participant MUD as Project MUD
    participant DB as 내 고객 DB
    나->>MUD: python -m mud canary make crm-prod --n 50
    MUD-->>나: 미끼 기록 50건 (JSON)
    나->>DB: 미끼 기록을 고객 표에 넣음
    Note over DB: 발송·마케팅 대상에서는 제외
    DB--xDB: (유출 발생)
    MUD-->>나: "crm-prod에 심은 기록이 쓰였음"
```

```sh
# 미끼 메일을 받을 내 도메인과 미끼 주소 서버를 알려 줍니다.
export MUD_HMAC_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
export MUD_CANARY_DOMAIN="mail.내도메인.example"
export MUD_PUBLIC_BASE="https://내서버.example"

# crm-prod라는 이름으로 미끼 기록 50건을 만듭니다.
python -m mud canary make crm-prod --n 50 --include-link

# 미끼 주소로 메일이 왔다면, 어디에 심은 기록인지 찾습니다.
python -m mud canary lookup 받은주소@mail.내도메인.example
```

- 미끼 기록은 **내가 가진 시스템이나 동의한 조직의 시스템에만** 넣습니다.
- 실제 고객에게 가는 문자·메일 발송 대상에서 미끼 기록을 빼 두어야 합니다. 방법은 [API 안내](docs/API.md)에 있습니다.
- `MUD_HMAC_KEY`는 비밀값입니다. 저장소에 넣지 말고, 잃어버리면 기존 미끼를 찾을 수 없으니 안전한 곳에 따로 보관합니다.

### 2. 회사 시스템과 연결하기 (기업 연동 API)

운영자가 조직을 등록하면 API 키가 한 번만 표시됩니다.

```sh
python -m mud.org_api org-add 우리회사
MUD_ENABLE_ORG_API=1 python -m uvicorn mud.web:app --host 127.0.0.1 --port 8087 --no-access-log
```

```sh
# 미끼 기록 받기
curl -X POST https://내서버.example/api/v1/decoys \
  -H "Authorization: Bearer <API 키>" -H "Content-Type: application/json" \
  -d '{"placement": "crm-prod", "n": 50, "format": "json", "with_link": true}'

# 새 감지 확인
curl https://내서버.example/api/v1/alerts -H "Authorization: Bearer <API 키>"

# 신고에 쓸 자료 받기
curl "https://내서버.example/api/v1/incidents/<사건 번호>/report?format=md" -H "Authorization: Bearer <API 키>"
```

- 기업 API는 기본으로 꺼져 있습니다. `MUD_ENABLE_ORG_API=1`을 줄 때만 `/api/v1` 주소가 생깁니다.
- 조직끼리 자료가 섞이지 않습니다. 다른 조직의 미끼와 사건은 보이지 않습니다.
- 신고 자료는 만들어 주기만 합니다. 제출은 사람이 합니다. 신고 의무가 있는지는 회사가 법무 담당과 확인합니다.

## 대시보드

```sh
python -m uvicorn mud.web:app --host 127.0.0.1 --port 8087 --no-access-log
```

브라우저에서 `http://127.0.0.1:8087/`을 열면 측정 결과, KISA 보안 공지, 미끼 감지 현황이 한 화면에 보입니다. `/privacy`에는 털린 내 정보 찾기 같은 공식 서비스 안내가 있습니다.

## 효과를 어떻게 재나

```mermaid
flowchart LR
    P[가짜 비율 0% → 99%] --> S[도둑의 이익 계산]
    C[분류 프로그램이<br>가짜를 가려내는 능력] --> S
    S --> B[평균 이익이 0이 되는 지점]
```

세 명령(`distinguish`, `simulate`, `bench`)의 결과는 `results/` 폴더에 쌓이고 대시보드가 읽어 보여 줍니다.

- `simulate`는 훔친 자료에 가짜가 섞인 비율별로 도둑이 남기는 돈을 계산합니다. 금액은 실제 시세가 아닌 가상 단위입니다.
- `distinguish`는 분류 프로그램이 두 가짜 묶음을 가려낼 수 있는지 시험합니다. 점수(AUC)가 0.5에 가까울수록 가려내지 못한다는 뜻입니다. 이름·지역 비율을 엉성하게(고르게) 만든 가짜는 0.78로 가려집니다. 비율을 현실에 맞추는 일이 그만큼 중요합니다.
- 다른 유출 자료와 맞춰 보는 도둑, 미끼가 감지된 뒤의 값어치 하락도 계산에 넣습니다. 계산식과 가정은 [계산 방법](docs/METHOD.md)에 있습니다.
- 두 묶음 모두 이 도구가 만든 가짜입니다. 진짜 개인정보로 시험한 결과가 아니므로, 점수는 "가짜끼리의 차이"만 보여 줍니다.

아래 그림은 `results/` 폴더의 측정값으로 그렸습니다. `python scripts/build_readme_charts.py`로 다시 만듭니다.

<img src="docs/img/effect-profit.svg" alt="가짜 비율이 0%에서 99%로 늘수록 도둑의 평균 이익이 줄고, 가짜가 약 68%를 넘으면 평균 이익이 0 아래로 내려가는 선 그래프" width="720">

가짜 비율이 높아질수록 도둑의 평균 이익이 줄어듭니다. 이 계산에서는 가짜가 약 68%를 넘으면 평균 이익이 0 아래로 내려갑니다. 금액은 가정을 넣어 계산한 가상 단위이고 실제 시세가 아닙니다. 이 숫자가 어떤 식과 가정값에서 나오는지는 [계산 방법](docs/METHOD.md#손익분기-가짜-비율은-어떻게-나오나)에 손으로 따라 할 수 있게 적었습니다.

이 68%는 훔친 사본 안에서 가짜가 차지하는 몫입니다. 진짜 기록을 그대로 두고 가짜만 더한다면 가짜가 진짜의 두 배를 넘어야 이 비율에 닿습니다. 가짜를 만들고 두는 비용까지 따지면 결과가 달라집니다([한계](#한계)).

<img src="docs/img/effect-probability.svg" alt="가짜 비율이 늘수록 도둑이 이익을 볼 확률이 100% 가까이에서 0%로 떨어지는 선 그래프" width="720">

같은 계산에서 도둑이 이익을 볼 확률입니다. 가짜가 절반일 때는 약 85%이고, 가짜가 90%를 넘으면 0에 가깝습니다.

<img src="docs/img/effect-distinguish.svg" alt="조건과 분류 방법별 구별 점수 가로 막대 그래프. 현실 비율로 만든 묶음은 0.5 근처, 비율을 고르게 만든 묶음은 0.78, 이메일 끝 숫자를 지운 묶음은 0.90" width="720">

막대가 0.5 선에 가까우면 분류 프로그램이 가려내지 못했다는 뜻입니다. 현실 비율로 만든 묶음(A)은 0.5 근처에 머뭅니다. A로 배운 프로그램은 B도 가려내지 못했습니다(0.51~0.52). 비율을 고르게 만든 묶음은 0.78, 이메일 끝 숫자를 지운 묶음은 0.90으로 가려집니다. 모두 가짜 묶음끼리 잰 값입니다.

<img src="docs/img/effect-regions.svg" alt="17개 시도별로 만든 기록의 비율 막대와 설정한 목표 비율 표시가 거의 겹치는 그래프" width="720">

가짜 기록 100만 건을 지역별로 세어, 설정한 목표 비율과 견주었습니다. 막대(만든 기록)와 세로 표시(목표)가 거의 겹칩니다.

## 명령

| 명령 | 하는 일 |
| --- | --- |
| `generate` | 가짜 기록을 만듭니다. `--rows` 건수, `--format csv`, `--seed` 난수 씨앗, `--workers` 동시 작업 수, `--style realistic\|marked`. 같은 이름과 설정으로 다시 실행하면 이미 만든 부분은 건너뜁니다. |
| `validate` | 만든 기록을 검사합니다. 문제가 있으면 종료 코드 1을 돌려주고 결과를 `results/validation.json`에 씁니다. |
| `distinguish` | 분류 프로그램이 두 가짜 묶음을 구별할 수 있는지 시험합니다. |
| `simulate` | 가짜 비율에 따라 도둑의 이익이 어떻게 바뀌는지 계산합니다. |
| `bench` | 100만 건을 만들고 검사하는 데 걸린 시간과 메모리를 잽니다. |
| `honeytoken` | 미끼 주소를 발급·폐기하고 감지 기록을 봅니다. `honeytoken env`는 가짜 `.env` 키 파일을 만듭니다([안내](docs/ENV_DECOY.md)). |
| `canary` | 미끼 기록을 만들고(`make`), 어디서 샜는지 찾고(`lookup`), 받은 메일 주소를 기록합니다(`hit`). |
| `notices` | `notices collect`로 KISA 공지와 보도자료를 모읍니다. |
| `health` | 디스크, 메모리, 결과 파일 갱신 시각을 확인합니다. |

각 명령의 옵션은 `python -m mud <명령> --help`로 확인합니다.
테스트는 `python -m pytest -q tests`로 실행합니다.

## 서버에 올리기

- 우분투 서버 한 대에 설치하는 방법은 [배포 안내](deploy/README.md)에 있습니다. `deploy/setup_ubuntu.sh`가 웹 서버(Caddy), 방화벽, 서비스 등록까지 합니다.
- `docker compose up --build`로 대시보드만 띄울 수도 있습니다. 이 컴퓨터의 8087 포트로만 요청을 받습니다.
- 운영과 복구는 [운영 안내](docs/OPERATIONS.md)와 [복구 안내](docs/RECOVERY.md)에 있습니다.

## 보안

이 프로젝트는 스스로가 공격 대상이 될 수 있다고 보고 만들었습니다.

| 지키는 것 | 방법 |
| --- | --- |
| 실제 개인정보 | 다루지 않습니다. 저장소·서버 어디에도 실제 인물 자료가 없습니다. |
| 만든 기록·미끼 대장 | `data/`에만 두고 공개하지 않습니다. 공개 서버에는 집계 숫자만 갑니다. |
| 접속자 정보 | 미끼 주소를 연 사람의 IP·브라우저 정보를 기본으로 저장하지 않습니다. 조직이 신고 증거용으로 켠 경우에만 그 조직의 미끼에 한해 저장하고, 보존 기간(기본 90일)이 지나면 지웁니다. |
| 비밀값 | 미끼 토큰과 API 키는 해시만 저장합니다. 원문은 발급할 때 한 번만 보여 줍니다. |
| 공개 화면 | 읽기 전용입니다. 쿠키·스크립트·외부 자원을 쓰지 않습니다. 한 주소의 요청 횟수를 제한하고, 쓰기 요청과 지나치게 긴 주소는 거절합니다. |
| 관리자 화면 | 내 컴퓨터에서만 열립니다. 비밀번호 해시, 로그인 실패 제한, 요청 위조 방지 토큰을 씁니다. |
| 기업 API | 기본으로 꺼져 있습니다. 키 인증, 요청 횟수·크기 제한, 조직 간 분리가 있습니다. 알림(웹훅)은 사설 주소로 보내지 않습니다. |
| 서버 | 앱은 권한 없는 전용 계정으로 돕니다. 방화벽은 SSH와 웹만 엽니다. 웹 서버는 접속 기록을 남기지 않습니다. |

취약점을 찾으면 [보안 제보 안내](SECURITY.md)대로 알려 주세요.

## 하지 않는 것

- 공격자의 시스템에 접근하거나 신원을 캐지 않습니다.
- 남의 사이트나 불법 거래처에 가짜 정보를 뿌리지 않습니다.
- 일부러 뚫리기 쉬운 서버를 열어 두지 않습니다.
- 주민등록번호·카드번호·상세주소를 만들지 않습니다.
- 만든 값으로 누군가에게 연락하거나 다른 서비스에 로그인을 시도하지 않습니다.

## 한계

- 이름·지역·나이의 비율은 공식 통계가 아니라 예시로 정한 값입니다. 통계를 아는 쪽은 비율의 어색함으로 가짜를 의심할 수 있습니다.
- 미끼 수백 건은 "가려내기 어렵게" 하기보다 "유출을 알아채는" 용도입니다. 이 계산에서 평균 이익을 0 아래로 내리려면 가짜가 진짜의 두 배를 넘어야 합니다.
- 진짜 기록을 그대로 두고 가짜를 더하면서 가짜를 만들고 두는 비용에 상한을 둔 모의 계산에서는, 시험한 비용 범위 안에서 도둑의 평균 이익이 0 아래로 내려가지 않았습니다. 이 방식에서 섞기는 이익을 줄이는 데 그쳤습니다.
- `realistic` 전화번호는 배정되지 않는 국번(`010-1XXX`)을 씁니다. 전화번호가 그대로 보이는 사본에서는 이 규칙을 아는 도둑이 비용 없이 가짜를 걸러 낼 수 있고, 그러면 가짜 비율을 높여도 평균 이익을 0까지 낮추지 못합니다.
- 미끼 목록이 자료와 함께 새면 도둑이 미끼를 피해 갈 수 있어 효과가 줄어듭니다.
- 모의 계산에서 같은 비용으로 도둑의 평균 이익을 가장 크게 낮춘 섞는 방식은 미끼 감지가 거의 일어나지 않았습니다. 이익을 낮추는 일과 유출을 알아채는 일은 한쪽을 얻으면 다른 쪽을 내주는 관계입니다.
- 효과 계산의 금액과 비율은 가정에 따라 달라지는 가상 계산입니다. 실제 시장을 잰 값이 아닙니다.
- 진짜 자료와 대조할 수 있는 공격자(예: 통신사·은행 조회가 가능한 쪽)는 가짜를 가려낼 수 있습니다.

## 바탕이 된 연구와 자료

이 프로젝트는 아래 공개 연구의 생각을 바탕으로 합니다.

| 자료 | 여기서 가져온 생각 |
| --- | --- |
| Juels & Rivest, "Honeywords: Making Password-Cracking Detectable", ACM CCS 2013 — [MIT 공개본](https://dspace.mit.edu/handle/1721.1/90627) | 진짜 옆에 가짜를 여러 개 두고, 가짜가 쓰이면 유출로 판단합니다. |
| DeBlasio 외, "Tripwire: Inferring Internet Site Compromise", ACM IMC 2017 — [소개 글](https://today.ucsd.edu/story/tripwire) | 아무도 쓸 일이 없는 계정을 심어 두면 사이트가 털린 사실을 알 수 있습니다. |
| Lopez-Paz & Oquab, "Revisiting Classifier Two-Sample Tests", ICLR 2017 — [arXiv](https://arxiv.org/abs/1610.06545) | 분류 프로그램이 두 묶음을 가려내지 못하면 두 묶음이 비슷하다고 봅니다(`distinguish` 명령). |
| Huang, Bauer & Reiter, "The Impact of Exposed Passwords on Honeyword Efficacy", USENIX Security 2024 — [arXiv](https://arxiv.org/abs/2309.10323) | 다른 유출 자료와 맞춰 보는 공격자에게는 가짜가 걸러집니다([한계](#한계)에 적은 약점). |
| Thomas 외, "Data Breaches, Phishing, or Malware? Understanding the Risks of Stolen Credentials", ACM CCS 2017 — [Google Research](https://research.google/pubs/pub46437/) | 훔친 계정 정보가 실제로 얼마나 다시 쓰이는지에 대한 측정입니다. |
| Agrawal & Kiernan, "Watermarking Relational Databases", VLDB 2002 — [저널판](https://www.doi.org/10.1007/S00778-003-0097-X) | 자료에 표시를 심어 어디서 샜는지 찾습니다. 이 프로젝트는 진짜 값을 고치지 않고 가짜 기록만 더합니다. |
| MITRE D3FEND, "Decoy Object" — [d3fend.mitre.org](https://d3fend.mitre.org/technique/d3f:DecoyObject) | 미끼를 쓰는 방어 기법의 표준 분류입니다. |
| 주민등록법 제37조 — [국가법령정보센터](https://www.law.go.kr/법령/주민등록법) | 거짓 주민등록번호를 만드는 프로그램의 유포를 금지합니다. 그래서 완성된 번호를 만들지 않습니다. |
| KISA 보호나라 보안 공지 — [kisa.or.kr](https://www.kisa.or.kr/) | 대시보드의 "최근 보안 공지" 출처입니다. 제목과 링크만 싣습니다. |

"가짜를 섞으면 훔친 자료의 시장 가격이 내려간다"를 실제 시장에서 잰 연구는 찾지 못했습니다. 이 부분은 이 프로젝트의 가정이고, `simulate`는 그 가정 아래의 계산입니다.

## 쓰는 공개 소프트웨어

| 이름 | 쓰임 | 라이선스 |
| --- | --- | --- |
| [FastAPI](https://github.com/fastapi/fastapi) | 웹 화면과 API | MIT |
| [Uvicorn](https://github.com/encode/uvicorn) | 웹 서버 | BSD-3-Clause |
| [Jinja](https://github.com/pallets/jinja) | 화면 틀 | BSD-3-Clause |
| [Polars](https://github.com/pola-rs/polars) | 대량 기록 생성·검사 | MIT |
| [NumPy](https://github.com/numpy/numpy) | 난수와 계산 | BSD-3-Clause(함께 묶인 일부 구성요소는 MIT 등) |
| [scikit-learn](https://github.com/scikit-learn/scikit-learn) | 구별 시험의 분류 프로그램 | BSD-3-Clause |
| [pytest](https://github.com/pytest-dev/pytest) | 테스트 | MIT |
| [Caddy](https://github.com/caddyserver/caddy) | 서버의 HTTPS 처리(배포할 때) | Apache-2.0 |

## 찾아보기 낱말

이 저장소가 다루는 주제입니다. 한국어: 합성 데이터, 가짜 개인정보 생성기, 테스트용 고객 데이터, 허니토큰, 미끼 기록, 유출 탐지, 개인정보 유출 대응, 반도체·배터리 공정 합성 자료. English: Korean synthetic PII generator, fake test data, honeytokens, canary records, data breach detection, deception, decoy keys, honey encryption, MCP server, agent skill.

## 라이선스

이 저장소의 코드와 문서는 [Apache-2.0](LICENSE)입니다. 출처를 밝히면 고쳐 쓰거나 회사에서 쓰는 것도 자유입니다.
