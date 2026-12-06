"""공식 API 출처 공통: HTTP 호출, 오류 종류, 사업자등록번호 검증.

출처마다 같은 모양의 부품으로 만든다. 한 출처가 막혀도 나머지는 계속 돌고,
새 출처는 부품 하나를 더하는 것으로 붙인다.
"""
from __future__ import annotations

import re
import time

import requests

from ..core.redact import redact

DATA_GO_KR = "https://apis.data.go.kr"


class SourceError(Exception):
    """이 출처에서 값을 받지 못함 (그 회사만 '확인 못 함'으로 두고 계속)."""


class QuotaExceeded(SourceError):
    """하루 호출 한도 초과 등: 이 출처는 당분간 못 쓴다 → 작업을 멈추고 나중에 이어서."""


class InsufficientBalance(SourceError):
    """유료 출처의 잔액 부족 → 작업을 멈추고 충전 뒤 이어서."""


class NotConfigured(SourceError):
    """인증키가 설정되지 않음."""


# 공공데이터포털 게이트웨이 오류 코드 → 무엇을 확인할지
_GATEWAY_HINT = {
    "12": "서비스 주소가 없거나 폐기됨",
    "20": "서비스 접근 거부",
    "22": "하루 호출 한도 초과",
    "30": "이 인증키로 활용신청(승인)된 서비스가 아님",
    "31": "활용 기간 만료",
    "32": "등록되지 않은 IP",
}


def gateway_reason(r) -> str:
    """공공데이터포털이 돌려준 오류 이유. 예: '코드 30 등록되지 않은 서비스키: 이 인증키로 ...'"""
    text = getattr(r, "text", "") or ""
    code = (re.search(r'returnReasonCode"?\s*[:>]\s*"?(\d+)', text) or [None, ""])[1]
    msg = (re.search(r'returnAuthMsg"?\s*[:>]\s*"?([^"<]+)', text) or [None, ""])[1].strip()
    if not code and not msg:
        return ""
    hint = _GATEWAY_HINT.get(code, "")
    return f"코드 {code} {msg}" + (f": {hint}" if hint else "")


def http_error(source: str, r) -> str:
    why = gateway_reason(r)
    return f"{source} 조회 실패 (HTTP {r.status_code}" + (f", {why})" if why else ")")


def digits(s) -> str:
    return re.sub(r"\D", "", str(s or ""))


def valid_brn(brn) -> bool:
    """사업자등록번호 10자리 검증 숫자 확인."""
    d = digits(brn)
    if len(d) != 10:
        return False
    w = (1, 3, 7, 1, 3, 7, 1, 3, 5)
    total = sum(int(c) * k for c, k in zip(d[:9], w)) + (int(d[8]) * 5) // 10
    return (10 - total % 10) % 10 == int(d[9])


def to_int(v):
    d = re.sub(r"[^\d-]", "", str(v if v is not None else ""))
    try:
        return int(d)
    except ValueError:
        return None


class Http:
    """requests 를 감싼 호출기. 시험에서는 같은 모양의 가짜로 바꿔 끼운다.

    - 호출 간 최소 간격(min_interval)으로 속도를 지킨다
    - 429 는 Retry-After 만큼 기다렸다 한 번 더 시도한다
    - 예외 문구에서 인증키를 지운다
    """

    def __init__(self, min_interval: float = 0.0, timeout: float = 20.0, secrets: tuple = ()):
        self.min_interval = min_interval
        self.timeout = timeout
        self.secrets = tuple(s for s in secrets if s)
        self._last = 0.0
        self.calls = 0

    def request(self, method: str, url: str, **kw):
        wait = self.min_interval - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        for attempt in (1, 2):
            self._last = time.time()
            self.calls += 1
            try:
                r = requests.request(method, url, timeout=self.timeout, **kw)
            except requests.RequestException as e:
                raise SourceError(self._clean(f"연결 실패: {type(e).__name__}")) from None
            if r.status_code == 429 and attempt == 1:
                time.sleep(min(60.0, float(r.headers.get("Retry-After") or 5)))
                continue
            return r
        return r

    def _clean(self, text: str) -> str:
        return redact(text, list(self.secrets))
