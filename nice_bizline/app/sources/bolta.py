"""볼타 사업자 프로필 조회 API. 유료: 상세 조회 성공 1건당 90원 (1포인트 = 1원).

인증은 HTTP Basic (API 키를 사용자 이름으로, 비밀번호는 빈 값). 문서의 예시가 두 가지라
테스트 키로 확인이 필요하다.
"""
from __future__ import annotations

import base64

from .base import InsufficientBalance, NotConfigured, QuotaExceeded, SourceError, digits

BASE = "https://xapi.bolta.io/v1"
DETAIL_COST = 90          # 원, 성공 1건당
_STATUS = {"ACTIVE": "계속사업자", "SUSPENDED": "휴업자", "CLOSED": "폐업자"}


class Bolta:
    name = "볼타"

    def __init__(self, key: str, http):
        self.key, self.http = key, http

    @property
    def test_mode(self) -> bool:
        return (self.key or "").startswith("test_")

    def _headers(self) -> dict:
        token = base64.b64encode(f"{self.key}:".encode()).decode()
        return {"Authorization": f"Basic {token}"}

    def detail(self, brn: str) -> dict | None:
        """회사 프로필 dict, 없는 번호면 None (요금 없음). 성공하면 90원이 든다."""
        if not self.key:
            raise NotConfigured("볼타 API 키가 없습니다")
        r = self.http.request("GET", f"{BASE}/businessProfiles/{digits(brn)}", headers=self._headers())
        if r.status_code == 404:
            return None
        if r.status_code in (402, 409):
            raise InsufficientBalance("볼타 포인트 잔액이 부족합니다")
        if r.status_code == 429:
            raise QuotaExceeded("볼타 호출 한도 초과")
        if r.status_code == 401:
            raise NotConfigured("볼타 API 키가 거부되었습니다")
        if r.status_code == 400:
            return None                      # 형식이 틀린 번호 (요금 없음)
        if r.status_code != 200:
            raise SourceError(f"볼타 조회 실패 (HTTP {r.status_code})")
        p = r.json() or {}
        addr, contact, ind = p.get("address") or {}, p.get("contact") or {}, p.get("industry") or {}
        std = ind.get("standardIndustry") or {}
        reg = p.get("registration") or {}
        sites = contact.get("websites") or []
        return {
            "상호": p.get("organizationName") or "",
            "영문상호": p.get("organizationNameEnglish") or "",
            "대표자": p.get("representativeName") or "",
            "법인등록번호": p.get("corporateRegistrationNumber") or "",
            "사업자구분": {"CORPORATE": "법인", "INDIVIDUAL": "개인"}.get(p.get("businessKind"), ""),
            "주소": addr.get("roadAddress") or "",
            "우편번호": addr.get("postalCode") or "",
            "대표번호": contact.get("phone") or "",
            "이메일": contact.get("email") or "",
            "홈페이지": sites[0] if sites else "",
            "업태": ind.get("businessType") or "",
            "종목": ind.get("businessItem") or "",
            "표준산업분류": std.get("name") or "",
            "개업일": p.get("openedOn") or "",
            "법인설립일": p.get("corporationEstablishedOn") or "",
            "볼타상태": _STATUS.get(reg.get("status"), ""),
        }
