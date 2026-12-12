# 한 표에서 키마다 다른 명단 열기

키 하나를 훔친 사람도 열어 본 명단이 실제 업무용인지 바로 판단하기 어렵게 여러 명단을 한 CSV에 섞습니다. 운영자는 각 명단에 미끼 기록을 넣고, 그 기록이 쓰이면 어느 번호의 키에 속한 명단인지 확인할 수 있습니다.

이 방식은 CSV를 평문으로 저장합니다. CSV를 읽을 수 있는 사람은 키 없이도 실제 행을 포함한 모든 행을 볼 수 있습니다. 이 도구는 각 행이 어느 명단에 속하는지 숨기고 변조를 확인합니다. 자료 자체를 지키려면 별도의 접근 제어와 암호화를 적용해야 합니다.

## 작동 원리

```text
업무 명단 ── 같은 크기의 합성 명단들 ── 선택한 경우 명단별 미끼
     │                       │
     └──── 명단마다 다른 키로 행에 표식 달기 ────┘
                          ↓
                순서를 섞은 CSV 한 개
                          │
     키로 맞는 행을 골라 사슬을 다시 만들고 봉인과 비교
```

도구는 열 이름과 값에 각각 UTF-8 바이트 길이를 붙인 뒤, 명단의 키로 HMAC-SHA256을 계산합니다. 앞 16바이트를 `mud_tag`에 16진수로 적습니다. 도구는 섞인 CSV에서 각 키에 맞는 행을 만난 순서대로 표식을 사슬로 잇습니다. 키별 사슬의 마지막 값은 순서를 섞어 `.seals.json`에 담습니다. 곁 파일에는 키 이름이나 역할을 적지 않습니다.

키를 넣으면 도구는 표식이 맞는 행만 골라냅니다. 자기 명단에서 행이 빠지거나 값이나 순서가 바뀌면 봉인이 어긋납니다. 다른 명단의 행만 바뀌면 자기 명단의 봉인은 맞을 수 있습니다. 어떤 행도 일치하지 않으면 도구는 이 묶음의 키가 아니라고 표시합니다. 그 키에 속한 행이 모두 사라졌을 때도 같은 결과가 나옵니다.

## 합성 자료로 실행하기

저장소의 Python 환경에서 다음 명령을 실행합니다. 아래는 PowerShell 예시입니다. 처음 실행할 때 쓸 새 출력 이름을 사용합니다.

```powershell
python -m mud generate --dataset keymix-input --rows 1000 --format csv
python -m mud keymix seal --real data/keymix-input/chunk-000000.csv --out data/keymix-store.csv --keys 3 --key-dir data/keymix-keys --seed 141
$realKey = Join-Path data/keymix-keys (Read-Host '화면에 나온 진짜 키 파일 이름')
python -m mud keymix open --store data/keymix-store.csv --key-file $realKey --out data/keymix-opened.csv
python -m mud keymix verify --store data/keymix-store.csv --key-file $realKey
```

`seal`은 원본과 열 순서가 같은 미끼 명단을 기존 생성기로 만듭니다. 다른 열이 필요한 CSV에는 `--profile`로 분야 틀 JSON을 지정합니다. 도구는 틀이나 기본 생성기가 지원하는 열을 받습니다. 기본 생성기의 값 형식을 사용하세요. 숫자만 적은 전화·계좌와 일반적인 날짜 표기 몇 가지도 맞춥니다. 도구는 원본의 전화·이메일·계좌 값과 우연히 일치하는 합성 행을 걸러냅니다. `--seed`는 시험에서 합성 자료를 재현할 때 씁니다. 키와 행을 섞는 순서는 무작위로 정합니다.

`seal`은 같은 이름 규칙과 크기, 수정 시각으로 모든 키 파일을 씁니다. 파일 권한은 POSIX에서 `0600`, Windows에서 소유자 전용으로 설정합니다. 이미 가진 32바이트 키를 쓰려면 `--real-key-file`에 파일을 지정합니다. 도구는 진짜 키의 **파일 이름**을 화면에 한 번만 보여 줍니다. `open`은 어느 키에든 같은 CSV 형식과 결과 메시지를 씁니다. 봉인이 맞으면 종료 코드는 `0`, 봉인이 어긋나면 `1`입니다. 일치한 행은 봉인이 어긋나도 남기므로 업무에 쓰기 전에 결과를 확인하세요.

키를 여러 곳에 나눠 두려면 다음 명령을 사용합니다. 모든 조각을 모아야 XOR로 원래 키를 복원할 수 있습니다. 조각을 잃으면 먼저 확보한 원본이나 백업이 필요합니다. `join` 뒤에는 묶음의 봉인으로 복원한 키를 확인하세요.

```powershell
python -m mud keymix split --key-file $realKey --parts 3 --out-dir data/keymix-parts
python -m mud keymix join --parts data/keymix-parts/part-1.key data/keymix-parts/part-2.key data/keymix-parts/part-3.key --out data/keymix-joined.key
python -m mud keymix verify --store data/keymix-store.csv --key-file data/keymix-joined.key
python -m mud.keymix selftest
```

## 미끼 기록과 운영

- `--canaries`에 수를 주면 모든 명단에 같은 수의 합성 미끼를 더합니다. 기본 표에서는 `email` 열이 필요합니다. 기존 이메일 미끼 기능은 환경변수 `MUD_HMAC_KEY`와 설정한 `MUD_CANARY_DOMAIN`으로 동작합니다. 기존 `mud canary hit` 명령이 메일 수신을 기록하고 `mud canary lookup` 명령이 배치의 키 번호와 감지 기록을 보여 줍니다.
- 분야 틀에서는 틀의 ID 열과 숫자 표식 열이 필요합니다. 도구는 키 번호가 담긴 `.placements.json`을 만들고 분야 틀의 끝자리 표시를 넣습니다. 기존 `mud.profiles check` 명령은 같은 틀과 환경변수 `MUD_HMAC_KEY`로 기록을 대조합니다. 이 대조는 파일을 받아 실행합니다. 어느 쪽 대장에도 키의 역할은 적지 않습니다.
- 묶음마다 새 키 폴더를 사용합니다. 그 폴더에서 파일 이름을 오름차순으로 놓으면 대장의 키 번호는 1부터 해당 순서를 가리킵니다.
- 업무에는 진짜 키로 열고 봉인을 확인한 명단만 씁니다. 진짜 키의 저장 위치, 파일 이름이나 백업 방식이 미끼 키와 다르게 보이지 않도록 관리합니다. 알림을 받는 곳과 자료 서버를 분리합니다.
- 묶음을 고치려면 원본을 고친 뒤 새 출력 경로에 다시 봉인합니다. CSV와 봉인 곁 파일을 함께 관리합니다.
- 본인 소유이거나 동의받은 시스템에서만 사용합니다. 주민등록번호는 뒷자리를 가린 형태만 사용합니다. 운영 전에는 자료 처리와 모니터링에 필요한 법적 검토를 각자 진행합니다.

## 구분 시험과 한계

`selftest`는 업무용 역할의 명단도 같은 생성기로 만듭니다. 키별 건수, CSV의 위치 분포, 16바이트 표식을 이루는 각 바이트 값의 분포를 살피고 카이제곱 검정의 p값을 표시합니다. 기존 문자열 특징을 사용하는 분류기는 합성 명단끼리 비교한 교차 검증 AUC를 계산합니다. AUC가 0.5에 가까우면 그 표본에서 그 분류기의 결과가 무작위에 가깝다는 뜻입니다.

실제 자료와 이미 유출된 자료를 대조하면 도둑은 실제 명단을 골라낼 수 있습니다. 모든 키를 가져가면 도둑은 각 명단을 모두 열어 비교할 수 있습니다. 키를 쓰는 모습을 보거나 알림을 운영하는 쪽을 알아내도 역할이 드러날 수 있습니다. 키가 K개면 행 수가 약 K배가 되며, 열 때에는 묶음을 처음부터 끝까지 훑습니다.

CSV가 유출됐을 때 내용도 보호해야 한다면, 별도의 설계로 접근이 제한된 암호화 저장소를 사용합니다. 이 예제에서는 평문 CSV의 행 표식과 봉인만 적용합니다.

## 선행 연구와 다른 점

이 보관 방식은 이미 알려진 기법들을 묶어서 만들었습니다.

키로 만든 표식으로 내 기록만 걸러 내는 방법은 Rivest의 "Chaffing and Winnowing"(1998, [링크](https://people.csail.mit.edu/rivest/pubs/Riv98a.prepub.txt))과 같은 원리입니다. 그 글은 키마다 다른 내용이 걸러지는 구성도 먼저 설명했습니다.

진짜 하나에 미끼 여러 개를 섞고 미끼가 쓰이면 경보를 울리는 방법은 Juels와 Rivest의 "Honeywords"(2013, [링크](https://dspace.mit.edu/handle/1721.1/90627))가 비밀번호에 먼저 썼습니다. 미끼를 묶음째 여러 개 두는 방법은 Bojinov 등의 "Kamouflage"(2010, [링크](https://crypto.stanford.edu/~dabo/pubs/abstracts/passwordmgr.html))에 있습니다.

감시되는 가짜 기록으로 유출을 알아채는 방법은 허니토큰이라고 부르며, Thinkst의 Canarytokens([링크](https://docs.canarytokens.org/guide/aws-keys-token)) 같은 도구가 씁니다.

우리가 한 일은 이 기법들을 고객 명단 표에 맞게 옮긴 것입니다.

미끼 키마다 합성 고객 명단을 하나씩 두었고, 각 명단에 서로 다른 감시용 주소를 넣었습니다.

그래서 경보가 울리면 어느 키가 새어 나갔는지 알 수 있습니다.

키별 명단은 해시 사슬로 묶어서, 누가 행을 바꾸면 알아챌 수 있게 했습니다.

2026년 12월에 찾아본 범위에서는 이 조합을 그대로 다룬 자료를 찾지 못했습니다. 다만 찾지 못했다는 말이 없다는 뜻은 아닙니다.

이 방식에는 한계가 있습니다. 합성 기록이 진짜와 통계로 구분되면 효과가 줄어듭니다(Golla 등, "On the Security of Cracking-Resistant Password Vaults", 2016, [링크](https://cispa.de/en/research/publications/76046-on-the-security-of-cracking-resistant-password-vaults)).

도둑이 다른 유출 자료와 맞춰 보면 진짜 기록을 고를 수도 있습니다.

이 방식은 암호화를 대신하지 않으며, 지금은 시범 구현입니다.
