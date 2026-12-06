"""국민연금 가입 사업장 내역 (공공데이터포털 3046071). 무료.

사업자번호는 앞 6자리만 공개된다. 그래서 사업장명 + 앞 6자리로 후보를 찾고,
사업장명이 정확히 같은 곳만 채택한다. 애매하면 쓰지 않는다.
"""
from __future__ import annotations

from ..core.matcher import _norm_company
from .base import DATA_GO_KR, NotConfigured, QuotaExceeded, SourceError, digits, to_int

BASE = DATA_GO_KR + "/B552015/NpsBplcInfoInqireServiceV2"


def _items(payload) -> list[dict]:
    body = ((payload or {}).get("response") or {}).get("body") or {}
    items = (body.get("items") or {})
    items = items.get("item") if isinstance(items, dict) else items
    if isinstance(items, dict):
        return [items]
    return list(items or [])


class Nps:
    name = "국민연금공단"

    def __init__(self, key: str, http):
        self.key, self.http = key, http

    def _get(self, op: str, params: dict) -> list[dict]:
        if not self.key:
            raise NotConfigured("공공데이터포털 공통키가 없습니다")
        r = self.http.request("GET", f"{BASE}/{op}", params={
            "serviceKey": self.key, "dataType": "json", "pageNo": 1, "numOfRows": 50, **params})
        if r.status_code == 429:
            raise QuotaExceeded("국민연금 호출 한도 초과")
        if r.status_code != 200:
            raise SourceError(f"국민연금 조회 실패 (HTTP {r.status_code})")
        try:
            data = r.json()
        except ValueError:
            if "LIMITED_NUMBER_OF_SERVICE_REQUESTS" in r.text:
                raise QuotaExceeded("국민연금 하루 호출 한도 초과") from None
            raise SourceError("국민연금 응답을 읽지 못함") from None
        return _items(data)

    def lookup(self, brn: str, company_name: str) -> dict | None:
        """{"가입자수": n, "업종": str, "기준연월": "YYYYMM"} 또는 None(대조 실패·내역 없음)."""
        name = (company_name or "").strip()
        if not name:
            return None
        want = _norm_company(name)
        prefix = digits(brn)[:6]
        cands = self._get("getBassInfoSearchV2", {"wkplNm": name, "bzowrRgstNo": prefix})
        exact = [c for c in cands
                 if _norm_company(c.get("wkplNm")) == want
                 and digits(c.get("bzowrRgstNo"))[:6] == prefix
                 and str(c.get("wkplJnngStcd") or "1") == "1"]        # 1 = 가입 중
        if len(exact) != 1:                    # 없거나 여러 곳 → 애매하므로 쓰지 않는다
            return None
        seq = exact[0].get("seq")
        detail = self._get("getDetailInfoSearchV2", {"seq": seq})
        if not detail:
            return None
        d = detail[0]
        return {
            "가입자수": to_int(d.get("jnngpCnt")),
            "업종": (d.get("vldtVlKrnNm") or d.get("wkplIntpCd") or "").strip(),
            "기준연월": str(exact[0].get("dataCrtYm") or ""),
        }
