"""운영자 `.env`에 심은 가짜 키를 알아보고 가짜 세션으로 돌린다."""

import hmac
from pathlib import Path
import re

from .honeytoken import MissingHmacKey, get_hmac_key

DEFAULT_PREFIX = "key_"
NAMES = ("API_KEY", "AUTH_TOKEN", "DB_PASSWORD")
# 실제 서비스 키처럼 보이는 접두사는 쓰지 않는다.
REAL_PREFIXES = ("akia", "asia", "ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_", "sk_", "pk_",
                 "rk_", "sk-", "xox", "aiza", "glpat-", "npm_", "shpat_")


def write_env(store, output, prefix=DEFAULT_PREFIX, header="", project="env-decoy"):
    """가짜 키를 등록하고 .env 파일로 쓴 뒤 발급 번호를 돌려준다."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", prefix) or prefix.lower().startswith(REAL_PREFIXES):
        raise ValueError("접두사는 영문·숫자·_·- 32자 이하이며 실제 서비스 키 모양이면 안 됩니다.")
    ids, lines = [], [f"# {header}"] if header else []
    for name in NAMES:
        token_id, token = store.issue(project, name, prefix)
        ids.append(token_id)
        lines.append(f"{name}={token}")
    with Path(output).open("x", encoding="utf-8", newline="\n") as file:
        file.write("\n".join(lines) + "\n")
    return ids


class EnvDecoy:
    """받은 키가 등록된 가짜 키이면 경보를 남기고 키마다 같은 가짜 세션 씨앗을 준다."""

    def __init__(self, store, gate):
        self.store, self.gate = store, gate

    def check(self, key):
        try:
            if not self.store.record(key):
                return None
            return hmac.digest(get_hmac_key(), b"envdecoy\0" + key.encode("utf-8"), "sha256")
        except MissingHmacKey:
            return None
