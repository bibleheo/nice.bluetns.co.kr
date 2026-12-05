"""금융위원회 기업 기본정보(15043184) · 기업 재무정보(15043459). 무료, 법인만.

매출 조회에는 법인등록번호가 필요하다. 기업 기본정보에서 회사명으로 찾은 뒤
사업자번호가 같은 회사만 연결한다.
"""
from __future__ import annotations

from .base import DATA_GO_KR, NotConfigured, QuotaExceeded, SourceError, digits, to_int

OUTLINE = DATA_GO_KR + "/1160100/service/GetCorpBasicInfoService_V2/getCorpOutline_V2"
FINANCE = DATA_GO_KR + "/1160100/service/GetFinaStatInfoService_V2/getSummFinaStat_V2"


def _items(payload) -> list[dict]:
    body = ((payload or {}).get("response") or {}).get("body") or {}
    items = (body.get("items") or {})
    items = items.get("item") if isinstance(items, dict) else items
    if isinstance(items, dict):
        return [items]
    return list(items or [])


class Fsc:
    name = "금융위원회"

    def __init__(self, key: str, http):
        self.key, self.http = key, http

    def _get(self, url: str, params: dict) -> list[dict]:
        if not self.key:
            raise NotConfigured("공공데이터포털 공통키가 없습니다")
        r = self.http.request("GET", url, params={
            "serviceKey": self.key, "resultType": "json", "pageNo": 1, "numOfRows": 50, **params})
        if r.status_code == 429:
            raise QuotaExceeded("금융위원회 호출 한도 초과")
        if r.status_code != 200:
            raise SourceError(f"금융위원회 조회 실패 (HTTP {r.status_code})")
        try:
            return _items(r.json())
        except ValueError:
            if "LIMITED_NUMBER_OF_SERVICE_REQUESTS" in r.text:
                raise QuotaExceeded("금융위원회 하루 호출 한도 초과") from None
            raise SourceError("금융위원회 응답을 읽지 못함") from None

    def find_crno(self, brn: str, company_name: str) -> str | None:
        """회사명으로 찾아 사업자번호가 같은 법인의 법인등록번호를 돌려준다."""
        want = digits(brn)
        name = (company_name or "").strip()
        if not name:
            return None
        for row in self._get(OUTLINE, {"corpNm": name}):
            if digits(row.get("bzno")) == want and digits(row.get("crno")):
                return digits(row.get("crno"))
        return None

    def revenue(self, crno: str) -> dict | None:
        """{"매출액": 원, "영업이익": 원, "결산연도": "YYYY"} — 가장 최근 연도. 없으면 None."""
        rows = self._get(FINANCE, {"crno": digits(crno)})
        best = None
        for row in rows:
            sales = to_int(row.get("enpSaleAmt"))
            year = str(row.get("bizYear") or "")
            if sales is None or not year:
                continue
            # 같은 해에 연결·별도가 함께 오면 큰 쪽(연결)을 쓴다
            key = (year, sales)
            if best is None or key > best[0]:
                best = (key, row)
        if best is None:
            return None
        row = best[1]
        return {"매출액": to_int(row.get("enpSaleAmt")),
                "영업이익": to_int(row.get("enpBzopPft")),
                "결산연도": str(row.get("bizYear"))}
