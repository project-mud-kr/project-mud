"""운영자 `.env`에 심은 가짜 키를 알아보고 가짜 세션으로 돌린다."""

import hmac
from pathlib import Path
import re

from .honeytoken import MissingHmacKey, get_hmac_key

DEFAULT_PREFIX = "key_"
ENV_PROJECT = "env-decoy"
NAMES = ("API_KEY", "AUTH_TOKEN", "DB_PASSWORD")
# 실제 서비스 키 형식(AWS·GitHub·Stripe·Slack·Google·GitLab·npm·Shopify·OpenAI류)이 들어 있으면 막는다.
REAL_KEY = re.compile(
    r"(?i)(?:AKIA|ASIA|AGPA|AIDA|AROA)[0-9A-Z]{4}|gh[pousr]_|github_pat_|(?:sk|pk|rk)_(?:live|test)|"
    r"sk-|xox[abprs]-|AIza|glpat-|npm_|shpat_|shpss_"
)
MAIL_DOMAIN = "decoy-mail.example.test"
LINK_BASE = "https://decoy-link.example.test"


class DecoyOrg(dict):
    """가짜 키로 들어온 조직 자리표시자. 일반 dict와 구별한다."""

    def __init__(self, seed):
        super().__init__(id=-1, key_hash=b"", has_webhook=False)
        self.seed = seed


def write_env(store, output, prefix=DEFAULT_PREFIX, header=""):
    """가짜 키를 등록하고 .env 파일로 쓴 뒤 발급 번호를 돌려준다."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", prefix) or REAL_KEY.search(prefix + "A0" * 20) or REAL_KEY.search(header) \
            or "\n" in header or "\r" in header:
        raise ValueError("접두사·머리글은 한 줄이며 실제 서비스 키 모양이면 안 됩니다.")
    ids, lines = [], [f"# {header}"] if header else []
    try:
        for name in NAMES:
            while True:
                token_id, token = store.issue(ENV_PROJECT, name, prefix)
                if not REAL_KEY.search(token):
                    break
                store.revoke(token_id)
            ids.append(token_id)
            lines.append(f"{name}={token}")
        with Path(output).open("x", encoding="utf-8", newline="\n") as file:
            file.write("\n".join(lines) + "\n")
    except BaseException:
        for token_id in ids:
            store.revoke(token_id)
        raise
    return ids


class EnvDecoy:
    """받은 키가 `.env` 전용 가짜 키이면 경보를 남기고 키마다 같은 가짜 세션 씨앗을 준다."""

    def __init__(self, store, gate):
        self.store, self.gate = store, gate

    def check(self, key):
        try:
            digest = hmac.digest(get_hmac_key(), key.encode("utf-8"), "sha256")
            found = False
            for stored in self.store.active_digests(ENV_PROJECT):  # 일찍 끝내지 않고 모두 상수 시간 비교한다.
                found |= hmac.compare_digest(stored, digest)
            if not found or not self.store.record(key, project=ENV_PROJECT):
                return None
            return hmac.digest(get_hmac_key(), b"envdecoy\0" + key.encode("utf-8"), "sha256")
        except MissingHmacKey:
            return None
