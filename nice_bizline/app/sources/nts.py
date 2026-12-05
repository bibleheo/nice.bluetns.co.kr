"""국세청 사업자등록 상태조회 (공공데이터포털 15081808). 무료, 한 번에 100건."""
from __future__ import annotations

from .base import NotConfigured, QuotaExceeded, SourceError, digits

URL = "https://api.odcloud.kr/api/nts-businessman/v1/status"
_STATUS = {"01": "계속사업자", "02": "휴업자", "03": "폐업자"}


class NtsStatus:
    name = "국세청"
    BATCH = 100

    def __init__(self, key: str, http):
        self.key, self.http = key, http

    def check(self, brns: list[str]) -> dict[str, dict]:
        """{사업자번호: {"상태": 계속사업자|휴업자|폐업자|미등록, "과세유형": str, "폐업일": str}}"""
        if not self.key:
            raise NotConfigured("공공데이터포털 공통키가 없습니다")
        out: dict[str, dict] = {}
        nums = [digits(b) for b in brns]
        for i in range(0, len(nums), self.BATCH):
            chunk = nums[i:i + self.BATCH]
            r = self.http.request("POST", URL, params={"serviceKey": self.key},
                                  json={"b_no": chunk})
            if r.status_code == 429:
                raise QuotaExceeded("국세청 상태조회 호출 한도 초과")
            if r.status_code != 200:
                raise SourceError(f"국세청 상태조회 실패 (HTTP {r.status_code})")
            for row in (r.json() or {}).get("data") or []:
                code = str(row.get("b_stt_cd") or "")
                out[digits(row.get("b_no"))] = {
                    "상태": _STATUS.get(code, "미등록"),
                    "과세유형": (row.get("tax_type") or "").strip(),
                    "폐업일": (row.get("end_dt") or "").strip(),
                }
        return out
