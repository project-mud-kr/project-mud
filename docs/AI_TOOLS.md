# AI 도구에서 Project MUD 쓰기

MCP는 AI 도구가 다른 프로그램의 기능을 호출할 수 있게 하는 연결 규약입니다. 이 서버를 연결하면 AI 도구가 표준 입출력(stdio)으로 요청을 보내고, 내 컴퓨터에서 합성 자료 생성과 미끼 대조를 실행할 수 있습니다.

## 설치와 연결

가상환경을 켜고 저장소 뿌리에서 설치합니다.

```sh
python -m pip install -e ".[mcp]"
```

아래는 로컬 stdio 서버를 등록하는 설정입니다. `command`는 위 명령에 쓴 Python 실행 파일의 절대 경로로, `MUD_MCP_DIR`는 자료를 보관할 로컬 폴더의 절대 경로로 바꿉니다. Windows 경로에서 역슬래시를 쓰면 JSON 안에서는 두 번 씁니다.

```json
{
  "mcpServers": {
    "project-mud": {
      "command": "<설치에 쓴 Python 실행 파일의 절대 경로>",
      "args": ["-m", "mud.mcp_server"],
      "env": {
        "MUD_MCP_DIR": "<자료를 보관할 로컬 폴더의 절대 경로>",
        "MUD_MCP_MAX_ROWS": "100000"
      }
    }
  }
}
```

- Claude Code는 프로젝트 뿌리의 `.mcp.json`에 서버 항목을 넣습니다. 이미 `mcpServers`가 있으면 그 안에 `project-mud` 항목을 추가합니다. 프로젝트 서버 승인 요청이 표시되면 실행 명령과 폴더를 확인합니다. [Claude Code MCP 안내](https://code.claude.com/docs/en/mcp)
- Claude Desktop은 앱 설정에서 **Developer → Edit Config**를 열어 같은 서버 항목을 넣고 앱을 다시 시작합니다. [로컬 MCP 서버 연결 안내](https://modelcontextprotocol.io/docs/2026-07-28/develop/connect-local-servers)
- 그 밖의 도구는 각 도구의 MCP 설정 문서를 따릅니다. 로컬 stdio 연결을 지원하면 같은 실행 명령과 환경변수를 그 도구의 설정 형식으로 옮깁니다.

미끼를 발급하고 대조하려면 서버 프로세스 환경에 `MUD_HMAC_KEY`를 설정합니다. 클라이언트가 환경변수를 자동으로 넘기지 않으면 그 클라이언트의 비공개 환경변수 설정 방식을 사용합니다. 같은 배치의 생성과 대조에는 같은 키를 씁니다. 키를 공유 설정이나 대화에 붙여 넣지 마세요.

## 스킬 복사

Claude Code에서 프로젝트 단위로 쓰려면 `skills/project-mud/` 폴더를 프로젝트의 `.claude/skills/` 아래에 복사합니다. 여러 프로젝트에서 쓰려면 `~/.claude/skills/` 아래에 복사합니다. 최종 경로는 `project-mud/SKILL.md`로 끝납니다. 다른 도구는 각 도구의 스킬 설치 문서를 따릅니다. [Claude Code 스킬 안내](https://code.claude.com/docs/en/skills)

## 예시 대화

| 이렇게 말할 수 있습니다 | 호출할 도구 |
| --- | --- |
| “시험용 가짜 고객 자료 1,000건을 `samples` 폴더에 만들어 줘.” | `generate_records`가 자료를 CSV로 저장하고 경로와 건수를 돌려줍니다. |
| “`samples/sensors.csv` 합성 표에 `plant_sensors` 틀로 `lab` 배치 미끼 행 두 개를 심어 줘.” | `generate_profile`이 미끼를 추가해 새 Parquet로 저장합니다. |
| “`incoming/sensors.csv`에 `plant_sensors` 틀의 `lab` 배치 미끼가 있는지 봐 줘.” | `check_profile`이 일치한 행 번호와 배치 이름을 돌려줍니다. |

## 안전 장치와 한계

- 도구가 받는 파일 경로는 작업 폴더 기준 상대 경로입니다. 기본 작업 폴더는 서버 실행 위치 아래 `mud-output`입니다. 절대 경로, `..`, 파일이나 폴더의 링크는 거절합니다. 기본 분야 틀과 생성 분포는 설치본에 포함된 설정을 읽습니다. 작업 폴더에는 본인이 관리하는 파일만 둡니다.
- 생성 건수는 기본 100,000건이며 `MUD_MCP_MAX_ROWS`로 조정할 수 있습니다. 고객 미끼는 기존 생성기의 제한에 따라 한 번에 최대 1,000건입니다. 가짜 고객 자료는 50건까지 답에 들어가며 더 많으면 지정한 폴더에 저장합니다.
- 서버는 네트워크 요청을 보내지 않고, 키가 필요한 도구는 키를 설정하라는 안내를 돌려줍니다. 가짜 고객 자료의 주민등록번호는 가려진 형식을 유지합니다. 미끼 대조는 행 번호나 배치 이름만 알려 주므로 의심 파일의 원문을 대화에 옮길 필요가 없습니다.
- 고객 미끼는 작업 폴더의 `canary/sets` 아래에 저장합니다. 로컬 대조와 자체 점검에 씁니다. 자체 점검은 해당 배치와 일반 합성 자료의 구별 가능성을 AUC로 보여 줍니다.
- 본인 소유이거나 동의받은 시스템에만 둡니다. 만든 값으로 연락, 가입, 로그인을 시도하거나 실제 유출 자료처럼 퍼뜨리지 않습니다. 생성 자료와 미끼 대장은 저장소에 올리지 않습니다.
