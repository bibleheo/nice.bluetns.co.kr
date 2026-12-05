"""근로복지공단 고용·산재보험 가입 현황 (공공데이터포털 15059256). 무료, 사업자번호 전체로 조회."""
from __future__ import annotations

import xml.etree.ElementTree as ET

from .base import DATA_GO_KR, NotConfigured, QuotaExceeded, SourceError, digits, to_int

URL = DATA_GO_KR + "/B490001/gySjbPstateInfoService/getGySjBoheomBsshItem"
EMPLOYMENT, INDUSTRIAL = "2", "1"      # opaBoheomFg: 2 고용보험, 1 산재보험


class Comwel:
    name = "근로복지공단"

    def __init__(self, key: str, http):
        self.key, self.http = key, http

    def lookup(self, brn: str, kind: str = EMPLOYMENT) -> dict | None:
        """{"인원": 합계, "사업장수": n, "업종": str, "성립일": str} 또는 None(가입 내역 없음)."""
        if not self.key:
            raise NotConfigured("공공데이터포털 공통키가 없습니다")
        want = digits(brn)
        # 주의: 파라미터 이름이 v_saeopjaDrno 다. 다른 이름을 쓰면 전국 목록이 조용히 돌아온다.
        r = self.http.request("GET", URL, params={
            "serviceKey": self.key, "v_saeopjaDrno": want, "opaBoheomFg": kind,
            "pageNo": 1, "numOfRows": 100})
        if r.status_code == 429:
            raise QuotaExceeded("근로복지공단 호출 한도 초과")
        if r.status_code != 200:
            raise SourceError(f"근로복지공단 조회 실패 (HTTP {r.status_code})")
        try:
            root = ET.fromstring(r.text)
        except ET.ParseError:
            raise SourceError("근로복지공단 응답을 읽지 못함") from None
        code = (root.findtext(".//resultCode") or root.findtext(".//returnReasonCode") or "").strip()
        if code in ("22", "LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR"):
            raise QuotaExceeded("근로복지공단 하루 호출 한도 초과")
        if code and code not in ("00", "0", "03"):       # 03 = 데이터 없음
            raise SourceError(f"근로복지공단 오류 코드 {code}")
        rows = []
        for item in root.iter("item"):
            got = digits(item.findtext("saeopjaDrno"))
            if got and got != want:        # 요청한 번호가 아닌 줄은 버린다 (전국 목록 방어)
                continue
            rows.append(item)
        if not rows:
            return None
        people = [to_int(i.findtext("sangsiInwonCnt")) for i in rows]
        first = rows[0]
        return {
            "인원": sum(p for p in people if p is not None),
            "사업장수": len(rows),
            "업종": (first.findtext("gyEopjongNm") or first.findtext("sjEopjongNm") or "").strip(),
            "성립일": (first.findtext("seongripDt") or "").strip(),
        }
