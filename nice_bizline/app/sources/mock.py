"""모의 출처: 인증키 없이 전체 흐름을 돌려 보기 위한 가짜 응답 (MOCK_MODE=1, 시험용).

사업자번호 숫자로 값이 정해져 매번 같은 결과가 나온다.
"""
from __future__ import annotations

from .base import InsufficientBalance, digits


def _n(brn: str) -> int:
    return int(digits(brn)[-4:] or 0)


class MockNts:
    name = "국세청(모의)"

    def check(self, brns):
        return {digits(b): {"상태": "폐업자" if _n(b) % 10 == 9 else "계속사업자",
                            "과세유형": "부가가치세 일반과세자", "폐업일": ""} for b in brns}


class MockComwel:
    name = "근로복지공단(모의)"

    def lookup(self, brn, kind="2"):
        n = _n(brn)
        if n % 7 == 0:
            return None
        return {"인원": n % 300, "사업장수": 1, "업종": ["소프트웨어 개발업", "건설업", "도매업"][n % 3],
                "성립일": "20120117"}


class MockNps:
    name = "국민연금공단(모의)"

    def lookup(self, brn, company_name):
        return {"가입자수": _n(brn) % 50 + 3, "업종": "기타", "기준연월": "202610"}


class MockFsc:
    name = "금융위원회(모의)"

    def find_crno(self, brn, company_name):
        return None if _n(brn) % 4 == 0 else "110111" + digits(brn)[-7:]

    def revenue(self, crno):
        n = int(crno[-4:])
        return {"매출액": (n % 500) * 100_000_000, "영업이익": 0, "결산연도": "2025"}


class MockBolta:
    name = "볼타(모의)"
    test_mode = False

    def __init__(self, balance: int | None = None, names: dict | None = None):
        self.balance, self.names, self.calls = balance, names or {}, 0

    def detail(self, brn):
        if self.balance is not None:
            if self.balance < 90:
                raise InsufficientBalance("볼타 포인트 잔액이 부족합니다")
            self.balance -= 90
        self.calls += 1
        d = digits(brn)
        if _n(d) % 13 == 0:
            return None
        return {"상호": self.names.get(d, f"모의회사{d[-4:]}"), "영문상호": "", "대표자": "홍*동",
                "법인등록번호": "", "사업자구분": "법인", "주소": "서울특별시 서초구 강남대로 1",
                "우편번호": "06524", "대표번호": f"02-555-{d[-4:]}", "이메일": "", "홈페이지": "",
                "업태": "서비스", "종목": "소프트웨어", "표준산업분류": "응용 소프트웨어 개발 및 공급업",
                "개업일": "2012-01-17", "법인설립일": "2012-01-17", "볼타상태": "계속사업자"}
