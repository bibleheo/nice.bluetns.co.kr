"""출처 모듈 시험: 가짜 HTTP 응답으로 해석·오류 처리를 확인한다 (실제 호출 없음)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from nice_bizline.app.sources.base import (InsufficientBalance, NotConfigured,  # noqa: E402
                                           QuotaExceeded, valid_brn)
from nice_bizline.app.sources.bolta import Bolta  # noqa: E402
from nice_bizline.app.sources.comwel import Comwel  # noqa: E402
from nice_bizline.app.sources.nts import NtsStatus  # noqa: E402


class R:
    def __init__(self, status=200, json=None, text=""):
        self.status_code, self._json, self.text, self.headers = status, json, text, {}

    def json(self):
        return self._json


class FakeHttp:
    def __init__(self, *responses):
        self.responses, self.sent = list(responses), []

    def request(self, method, url, **kw):
        self.sent.append((method, url, kw))
        return self.responses.pop(0)


def test_valid_brn():
    assert valid_brn("124-81-00998") and valid_brn("1148693156")
    assert not valid_brn("123-45-67890") and not valid_brn("12345") and not valid_brn(None)


def test_nts_batches_and_maps_status():
    brns = [f"{i:010d}" for i in range(150)]
    http = FakeHttp(R(json={"data": [{"b_no": brns[0], "b_stt_cd": "01", "tax_type": "일반"},
                                    {"b_no": brns[1], "b_stt_cd": "03", "end_dt": "20240101"}]}),
                    R(json={"data": [{"b_no": brns[100], "b_stt_cd": ""}]}))
    out = NtsStatus("k", http).check(brns)
    assert len(http.sent) == 2 and len(http.sent[0][2]["json"]["b_no"]) == 100
    assert out[brns[0]]["상태"] == "계속사업자" and out[brns[1]]["상태"] == "폐업자"
    assert out[brns[100]]["상태"] == "미등록"


def test_nts_needs_key_and_quota():
    with pytest.raises(NotConfigured):
        NtsStatus("", FakeHttp()).check(["1"])
    with pytest.raises(QuotaExceeded):
        NtsStatus("k", FakeHttp(R(status=429))).check(["1"])


XML = """<response><header><resultCode>00</resultCode></header><body><items>
<item><saeopjaDrno>1148693156</saeopjaDrno><sangsiInwonCnt>30</sangsiInwonCnt><gyEopjongNm>소프트웨어</gyEopjongNm></item>
<item><saeopjaDrno>1148693156</saeopjaDrno><sangsiInwonCnt>12</sangsiInwonCnt></item>
<item><saeopjaDrno>9999999999</saeopjaDrno><sangsiInwonCnt>5000</sangsiInwonCnt></item>
</items></body></response>"""


def test_comwel_sums_workplaces_and_drops_other_numbers():
    http = FakeHttp(R(text=XML))
    got = Comwel("k", http).lookup("114-86-93156")
    assert got == {"인원": 42, "사업장수": 2, "업종": "소프트웨어", "성립일": ""}
    assert http.sent[0][2]["params"]["v_saeopjaDrno"] == "1148693156"


def test_comwel_none_and_quota():
    assert Comwel("k", FakeHttp(R(text="<response><header><resultCode>03</resultCode></header></response>"))
                  ).lookup("1148693156") is None
    with pytest.raises(QuotaExceeded):
        Comwel("k", FakeHttp(R(text="<r><resultCode>22</resultCode></r>"))).lookup("1148693156")


def test_bolta_maps_profile_and_errors():
    body = {"organizationName": "주식회사 블루", "representativeName": "허*경", "businessKind": "CORPORATE",
            "address": {"roadAddress": "서울 서초구"}, "contact": {"phone": "02-000-0000", "websites": ["a.kr"]},
            "industry": {"businessType": "서비스", "standardIndustry": {"name": "소프트웨어"}}}
    http = FakeHttp(R(json=body), R(status=404), R(status=402), R(status=401))
    b = Bolta("test_abc", http)
    got = b.detail("114-86-93156")
    assert got["상호"] == "주식회사 블루" and got["대표번호"] == "02-000-0000" and got["홈페이지"] == "a.kr"
    assert http.sent[0][1].endswith("/businessProfiles/1148693156") and b.test_mode
    assert "test_abc" not in http.sent[0][2]["headers"]["Authorization"]
    assert b.detail("1") is None
    with pytest.raises(InsufficientBalance):
        b.detail("1")
    with pytest.raises(NotConfigured):
        b.detail("1")


def test_gateway_reason_is_reported():
    from nice_bizline.app.sources.nps import Nps
    from nice_bizline.app.sources.base import SourceError
    body = ('{"OpenAPI_ServiceResponse":{"cmmMsgHeader":{"errMsg":"SERVICE_KEY_IS_NOT_REGISTERED_ERROR",'
            '"returnAuthMsg":"등록되지 않은 서비스키","returnReasonCode":"30"}}}')
    with pytest.raises(SourceError) as ei:
        Nps("k", FakeHttp(R(status=403, text=body))).lookup("1148693156", "블루")
    assert "HTTP 403" in str(ei.value) and "코드 30" in str(ei.value) and "활용신청" in str(ei.value)
    xml = "<OpenAPI_ServiceResponse><cmmMsgHeader><returnAuthMsg>해당 오픈API 서비스가 없거나 폐기됨</returnAuthMsg><returnReasonCode>12</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>"
    with pytest.raises(SourceError) as ei:
        Nps("k", FakeHttp(R(status=400, text=xml))).lookup("1148693156", "블루")
    assert "코드 12" in str(ei.value)
