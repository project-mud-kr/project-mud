# 기업 연동 API

회사 소유의 고객 DB, CRM, 백업에 미끼 기록을 심고 해당 기록이 쓰인 흔적을 접수할 수 있습니다. 회사 관리자가 조직을 등록하면 `/api/v1` 경로를 씁니다.

## 조직과 키 관리

서버에서 `MUD_HMAC_KEY`를 설정한 뒤 저장소 루트에서 실행합니다. 허니토큰 링크를 발급하려면 `MUD_PUBLIC_BASE`에 감지 서버의 HTTPS 기준 주소도 설정합니다. 메일 감지에는 회사가 관리하는 미끼 전용 메일 도메인을 `MUD_CANARY_DOMAIN`에 설정합니다. 여러 도메인은 쉼표로 구분합니다.

```sh
python -m mud.org_api org-add sample-team
python -m mud.org_api org-key sample-team
python -m mud.org_api org-disable sample-team
```

`org-add`와 `org-key`가 출력하는 `API_KEY`를 비밀 저장소에 넣습니다. SQLite에는 키의 해시만 남습니다. 키를 교체하면 이전 키는 즉시 만료됩니다. `org-disable`을 실행하면 해당 조직의 API 요청과 웹훅 발송을 중단합니다. 조직을 등록할 때 개인 이름, 주소, 비밀값을 쓰지 마세요.

## API 호출

모든 요청에 `Authorization: Bearer <키>`를 붙입니다. 호출 예시의 `MUD_API_BASE`에는 서버 기준 주소를 넣고, `MUD_ORG_KEY`에는 발급한 키를 넣습니다.

```sh
curl --fail-with-body "$MUD_API_BASE/api/v1/decoys" \
  -H "Authorization: Bearer $MUD_ORG_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"placement":"crm-backup","n":2,"format":"json","with_link":false}'

curl --fail-with-body "$MUD_API_BASE/api/v1/incidents" \
  -H "Authorization: Bearer $MUD_ORG_KEY"
```

회사 내부 시스템에서 일치한 기록이 발견되면 사용 흔적을 보냅니다. 아래 파이썬 예시는 배치 이름으로 보고합니다.

```python
from datetime import UTC, datetime
import json
import os
from urllib.request import Request, urlopen

payload = {
    "placement": "crm-backup",
    "observed_at": datetime.now(UTC).isoformat(),
    "kind": "data_seen",
    "evidence": {"note": "회사 내부 백업 감사에서 확인"},
}
request = Request(
    os.environ["MUD_API_BASE"].rstrip("/") + "/api/v1/hits",
    data=json.dumps(payload).encode("utf-8"),
    headers={
        "Authorization": "Bearer " + os.environ["MUD_ORG_KEY"],
        "Content-Type": "application/json",
    },
    method="POST",
)
with urlopen(request, timeout=10) as response:
    print(json.load(response)["incident_id"])
```

| 경로 | 요청과 응답 |
| --- | --- |
| `POST /decoys` | `placement`, `n`, `format`(`json` 또는 `csv`), `with_link`를 보냅니다. JSON은 `notice`와 `records` 배열을, CSV는 행마다 `notice` 열을 포함합니다. 링크를 켜면 `memo`에 링크가 들어갑니다. |
| `GET /placements` | 배치 이름, 누적 발급 건수, 감지 건수를 돌려줍니다. |
| `POST /hits` | `placement`, `email`, `token` 중 하나를 보냅니다. `observed_at`에는 시간대가 있는 관찰 시각, `kind`에는 `login_attempt`, `mail_received`, `data_seen`, `other` 중 하나를 넣습니다. `evidence`에는 필요한 경우 `ip`, `user_agent`, `note`를 넣습니다. |
| `GET /alerts?since=` | 해당 시각 이후 서버에 접수된 감지를 돌려줍니다. 다음 조회의 `since`에는 응답의 마지막 `received_at`을 사용합니다. |
| `GET /incidents` | 배치별 사건과 첫·마지막 감지 시각, 감지 건수, 종류별 건수를 돌려줍니다. |
| `GET /incidents/{id}/report?format=md` | 신고 자료를 반환합니다. `format=json`으로 구조화된 자료를 받을 수 있습니다. |

배치 이름은 영문자나 숫자로 시작하며 영문자, 숫자, 하이픈, 밑줄을 64자까지 쓸 수 있습니다. 별도로 조사할 장소마다 다른 이름을 붙이세요. 같은 이름으로 여러 번 발급하면 한 배치로 합산됩니다.

발급은 한 번에 1~1,000건, 조직마다 UTC 기준 하루 5,000건까지입니다. API 키마다 최근 60초 동안 요청 60건까지 허용합니다. 한도를 넘으면 `429`, 요청 본문이 64KB를 넘으면 `413`이 돌아옵니다. 키가 없거나 틀리면 `401`, 해당 조직에서 찾을 수 없는 배치나 미끼는 `404`로 응답합니다.

가짜 `.env` 키를 켠 서버에서는 등록된 가짜 키로 들어온 요청을 가짜 세션으로 돌립니다. `GET /placements` 같은 목록은 빈 목록, `POST /decoys`는 합성 미끼를 돌려주고 감지 경보가 남습니다. 등록되지 않은 키는 평소처럼 `401`입니다. 자세한 내용은 [가짜 `.env` 키](ENV_DECOY.md)에 있습니다.

## 회사 시스템에 심기

1. 회사 승인 범위에서 고객 DB의 시험용 레코드, CRM의 내부 점검 구역, 접근이 제한된 백업처럼 배치를 추적할 수 있는 위치를 선택합니다.
2. 회사 내부에 `is_decoy` 같은 표시 칸을 만들고 미끼에만 표시합니다. 원본 형식을 바꿀 수 없으면 별도 반입 대장에 내부 레코드 ID와 배치를 기록합니다.
3. 마케팅 대상, 이메일·문자 발송, 고객 통계, 외부 동기화와 실제 거래에서 표시된 기록을 제외합니다. 반입 후 시험 발송 목록과 외부 내보내기 목록에서 제외됐는지 확인합니다.
4. 어디에 언제 심었는지와 담당자를 적고, 발급 파일과 링크는 회사의 승인된 시스템과 비공개 기록에만 보관합니다.

## 웹훅과 증거 보관

등록할 때 `org-add`에 `--webhook`과 수신기의 공개 HTTPS 주소를 붙입니다. 기존 조직은 `org-key --webhook`으로 주소를 바꾸거나 `org-key --clear-webhook`으로 해제할 수 있습니다. 이 명령은 API 키도 교체합니다. 웹훅 본문에는 `incident_id`, `placement`, `observed_at`이 들어갑니다. 수신기는 `bytes.fromhex(WEBHOOK_SIGNING_KEY)`로 받은 키를 읽고, 수신한 본문 바이트 그대로 HMAC-SHA256을 계산합니다. `sha256=`을 앞에 붙인 값과 `X-MUD-Signature` 헤더를 `hmac.compare_digest`로 비교합니다.

사설·로컬 주소는 거부하며 주소가 다른 곳으로 이동하라는 응답은 따르지 않습니다. 감지를 저장한 뒤 웹훅을 보냅니다. 실패하면 1초, 2초, 4초 뒤에 한 번씩 다시 시도하고, 모두 실패하면 서버 로그에 사건 ID와 감지 ID를 기록합니다. 서버가 강제로 종료되면 진행 중인 전송은 끊길 수 있으므로 놓친 감지는 `GET /alerts`로 확인할 수 있습니다.

링크 감지는 기본 `minimal`에서 접속 IP와 User-Agent를 보관하지 않습니다. 조직 관리자가 `--evidence-mode full`을 켜면 새 링크 감지부터 두 항목을 사건 증거로 보관합니다. `/hits`로 보낸 증거에도 같은 보존기간을 적용합니다. 보존기간은 접수 시점부터 기본 90일이며, `--retention-days`로 새 증거의 기간을 설정합니다. 보존기간이 지나면 증거와 그 해시가 삭제되고 감지 시각과 종류는 사건 기록에 남습니다.
