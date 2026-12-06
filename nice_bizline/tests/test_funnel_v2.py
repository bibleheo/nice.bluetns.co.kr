"""리빌딩(v2) 시험: 공공데이터로 추리기 → 비용 확인 → 볼타 조회 → 결과 엑셀."""
import sys
from pathlib import Path

import openpyxl
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from nice_bizline.app.core import funnel as F  # noqa: E402
from nice_bizline.app.server import jobs as J  # noqa: E402
from nice_bizline.app.server.worker import run_job  # noqa: E402
from nice_bizline.app.sources import mock as M  # noqa: E402
from nice_bizline.app.sources.base import (InsufficientBalance, QuotaExceeded,  # noqa: E402
                                           valid_brn)


def brn(seed: int) -> str:
    """검증 숫자가 맞는 사업자번호를 만든다."""
    body = f"{seed:09d}"
    for d in "0123456789":
        if valid_brn(body + d):
            return body + d
    raise AssertionError


class Fake:
    """표로 응답하는 가짜 출처."""

    def __init__(self, emp=None, nps=None, rev=None, closed=(), ind=None, bolta=None):
        self.emp, self.npsd, self.rev = emp or {}, nps or {}, rev or {}
        self.closed, self.ind, self.bolta_d = set(closed), ind or {}, bolta or {}
        self.calls = {"comwel": 0, "nps": 0, "fsc": 0, "bolta": 0}
        self.fail_bolta = None

    # nts
    def check(self, brns):
        return {b: {"상태": "폐업자" if b in self.closed else "계속사업자", "과세유형": "", "폐업일": ""}
                for b in brns}

    # comwel / nps
    def lookup(self, b, name_or_kind="2"):
        raise NotImplementedError

    def src(self):
        me = self

        class Comwel:
            def lookup(self, b, kind="2"):
                me.calls["comwel"] += 1
                if b not in me.emp:
                    return None
                return {"인원": me.emp[b], "사업장수": 1, "업종": me.ind.get(b, "제조업"), "성립일": ""}

        class Nps:
            def lookup(self, b, name):
                me.calls["nps"] += 1
                return {"가입자수": me.npsd[b], "업종": "", "기준연월": "202610"} if b in me.npsd else None

        class Fsc:
            def find_crno(self, b, name):
                me.calls["fsc"] += 1
                return "1" * 13 if b in me.rev else None

            def revenue(self, crno):
                raise AssertionError("use by brn")

        class FscByBrn(Fsc):
            def find_crno(self, b, name):
                me.calls["fsc"] += 1
                return b if b in me.rev else None

            def revenue(self, crno):
                return {"매출액": me.rev[crno] * F.EOK, "영업이익": 0, "결산연도": "2025"}

        class Bolta:
            test_mode = False

            def detail(self, b):
                if me.fail_bolta and me.calls["bolta"] >= me.fail_bolta[0]:
                    raise me.fail_bolta[1]
                me.calls["bolta"] += 1
                return me.bolta_d.get(b)

        return F.Sources(nts=self, comwel=Comwel(), nps=Nps(), fsc=FscByBrn(), bolta=Bolta())


def run1(companies, criteria, fake, state=None, **kw):
    state = state or F.new_state()
    list(F.run_stage1(companies, F.Criteria.from_dict(criteria), fake.src(), state, **kw))
    return state


A, B, C, D = brn(101), brn(102), brn(103), brn(104)


def co(b, name="가나다"):
    return {"회사명": name, "사업자번호": b}


class TestStage1:
    def test_and_condition_filters_and_skips_revenue_call(self):
        fake = Fake(emp={A: 50, B: 5, C: 30}, rev={A: 100, C: 3})
        st = run1([co(A), co(B), co(C)], {"min_employees": 20, "min_revenue_eok": 10}, fake)
        assert st["rows"][A]["판정"] == F.PASS
        assert st["rows"][B]["판정"] == F.EXCLUDED and "종업원 수 미달" in st["rows"][B]["사유"]
        assert "매출 미달" in st["rows"][C]["사유"]
        assert fake.calls["fsc"] == 2            # B 는 종업원에서 탈락 → 매출 조회 안 함

    def test_or_condition(self):
        fake = Fake(emp={A: 50, B: 5}, rev={B: 100})
        st = run1([co(A), co(B)], {"min_employees": 20, "min_revenue_eok": 10, "mode": "OR"}, fake)
        assert st["rows"][A]["판정"] == st["rows"][B]["판정"] == F.PASS
        assert fake.calls["fsc"] == 1            # A 는 종업원으로 이미 통과

    def test_closed_and_invalid_and_duplicate(self):
        fake = Fake(emp={A: 50}, closed={B})
        st = run1([co(A), co(B), co("123-45-67890"), {"회사명": "번호없음"}, co(A)],
                  {"min_employees": 1}, fake)
        assert st["rows"][B]["사유"] == "폐업"
        assert [x["사유"] for x in st["invalid"]] == ["사업자번호 형식 오류", "사업자번호 없음",
                                                     "중복된 사업자번호"]
        assert fake.calls["comwel"] == 1         # 폐업은 더 조회하지 않음

    def test_missing_data_exclude_or_pass(self):
        fake = Fake()
        assert run1([co(A)], {"min_employees": 20}, fake)["rows"][A]["사유"] == "종업원 수 자료 없음"
        assert run1([co(A)], {"min_employees": 20, "missing": "pass"}, Fake())["rows"][A]["판정"] == F.PASS

    def test_nps_fallback_when_no_employment_insurance(self):
        st = run1([co(A)], {"min_employees": 20}, Fake(nps={A: 33}))
        assert st["rows"][A]["종업원수"] == 33 and st["rows"][A]["인원기준"] == "국민연금"

    def test_industry_include_and_exclude(self):
        fake = Fake(emp={A: 9, B: 9}, ind={A: "소프트웨어 개발업", B: "건설업"})
        st = run1([co(A), co(B)], {"industries": ["소프트웨어"]}, fake)
        assert st["rows"][A]["판정"] == F.PASS and "업종 불일치" in st["rows"][B]["사유"]
        st = run1([co(A), co(B)], {"industries": ["건설"], "industry_mode": "exclude"}, fake)
        assert st["rows"][A]["판정"] == F.PASS and "제외 업종" in st["rows"][B]["사유"]

    def test_resume_does_not_repeat_calls(self):
        fake = Fake(emp={A: 50, B: 50})
        n = iter([False, False, True])
        st = run1([co(A), co(B)], {"min_employees": 1}, fake, stop_check=lambda: next(n, True))
        assert len(st["rows"]) == 1 and not st["stage1_done"]
        st = run1([co(A), co(B)], {"min_employees": 1}, fake, state=st)
        assert st["stage1_done"] and fake.calls["comwel"] == 2

    def test_quota_raises_stop_and_keeps_progress(self):
        fake = Fake(emp={A: 50})
        src = fake.src()
        real = src.comwel.lookup

        def flaky(b, kind="2"):
            if b == B:
                raise QuotaExceeded("하루 호출 한도 초과")
            return real(b, kind)
        src.comwel.lookup = flaky
        st = F.new_state()
        with pytest.raises(F.Stop) as ei:
            list(F.run_stage1([co(A), co(B)], F.Criteria(min_employees=1), src, st))
        assert ei.value.kind == "quota" and A in st["rows"] and B not in st["rows"]


def detail(name="가나다", ceo="홍*동", tel="02-1"):
    return {"상호": name, "대표자": ceo, "대표번호": tel, "볼타상태": "계속사업자"}


class TestStage2:
    def _passed(self, fake, companies):
        return run1(companies, {"min_employees": 1}, fake)

    def test_cost_counts_only_found(self):
        fake = Fake(emp={A: 5, B: 5, C: 5}, bolta={A: detail(), B: detail("전혀다른상호")})
        st = self._passed(fake, [co(A), {"회사명": "가나다", "사업자번호": B}, co(C)])
        assert F.estimate_cost(st) == 270
        list(F.run_stage2(fake.src(), st))
        assert st["cost"] == 180                 # C 는 볼타에 없어 과금 없음
        assert st["rows"][A]["조회상태"] == F.OK and st["rows"][A]["대표번호"] == "02-1"
        assert st["rows"][B]["조회상태"] == F.CHECK and "상호 다름" in st["rows"][B]["볼타비고"]
        assert st["rows"][C]["조회상태"] == F.NOT_FOUND
        assert F.estimate_cost(st) == 0

    def test_masked_ceo_matches(self):
        fake = Fake(emp={A: 5, B: 5}, bolta={A: detail(), B: detail(ceo="김*수")})
        st = self._passed(fake, [dict(co(A), 대표자명="홍길동"), dict(co(B), 대표자명="홍길동")])
        list(F.run_stage2(fake.src(), st))
        assert st["rows"][A]["조회상태"] == F.OK
        assert "대표자명 다름" in st["rows"][B]["볼타비고"]

    def test_balance_stop_then_resume(self):
        fake = Fake(emp={A: 5, B: 5}, bolta={A: detail(), B: detail()})
        st = self._passed(fake, [co(A), co(B)])
        fake.fail_bolta = (1, InsufficientBalance("잔액 부족"))
        with pytest.raises(F.Stop) as ei:
            list(F.run_stage2(fake.src(), st))
        assert ei.value.kind == "balance" and st["cost"] == 90
        fake.fail_bolta = None
        list(F.run_stage2(fake.src(), st))
        assert st["cost"] == 180 and fake.calls["bolta"] == 2

    def test_budget_limit(self):
        fake = Fake(emp={A: 5, B: 5}, bolta={A: detail(), B: detail()})
        st = self._passed(fake, [co(A), co(B)])
        with pytest.raises(F.Stop) as ei:
            list(F.run_stage2(fake.src(), st, max_cost=100))
        assert ei.value.kind == "budget" and st["cost"] == 90


# ──────────────────────────────── worker 연동 ────────────────────────────────
def _xlsx(tmp_path, rows):
    wb = openpyxl.Workbook()
    wb.active.append(["회사명", "사업자번호", "대표자명"])
    for r in rows:
        wb.active.append(r)
    p = tmp_path / "in.xlsx"
    wb.save(p)
    return p.read_bytes()


ME = "me@bluetns.co.kr"


def _job(tmp_path, fake, options, rows=None):
    store = J.JobStore(str(tmp_path / "data"))
    rows = rows or [["가나다", A, "홍길동"], ["라마바", B, ""], ["사아자", C, ""], ["번호틀림", "1234567890", ""]]
    job = store.create(name="a.xlsx", input_bytes=_xlsx(tmp_path, rows), owner_email=ME,
                       options=dict(options, engine="v2"))
    return store, job


def _run(store, fake):
    job = store.claim_next()
    return run_job(store, job, {}, sources=fake.src())


class TestWorkerV2:
    def test_confirm_gate_then_approve(self, tmp_path):
        fake = Fake(emp={A: 50, B: 50, C: 2}, bolta={A: detail(), B: detail("라마바")})
        store, job = _job(tmp_path, fake, {"criteria": {"min_employees": 20}})
        assert _run(store, fake) == J.AWAITING
        meta = store.get(job["id"])
        assert meta["cost_estimate"] == 180 and meta["phase"] == "awaiting"
        assert meta["counts"]["passed"] == 2 and fake.calls["bolta"] == 0
        wb = openpyxl.load_workbook(store.result_path(job["id"]))
        assert wb.sheetnames == ["결과", "확인필요", "제외", "미발견·오류", "실행로그"]
        assert wb["결과"].max_row == 3 and wb["제외"].max_row == 2 and wb["미발견·오류"].max_row == 2

        assert not store.approve(job["id"], "other@bluetns.co.kr")
        assert store.approve(job["id"], ME)
        assert _run(store, fake) == J.DONE
        meta = store.get(job["id"])
        assert meta["counts"]["success"] == 2 and meta["counts"]["cost"] == 180
        assert fake.calls["comwel"] == 3         # 1단계는 다시 돌지 않음
        head = [c.value for c in openpyxl.load_workbook(store.result_path(job["id"]))["결과"][1]]
        row = [c.value for c in openpyxl.load_workbook(store.result_path(job["id"]))["결과"][2]]
        assert row[head.index("대표번호")] == "02-1" and row[head.index("조회상태")] == "성공"

    def test_skip_bolta_finishes_with_stage1(self, tmp_path):
        fake = Fake(emp={A: 50})
        store, job = _job(tmp_path, fake, {"criteria": {"min_employees": 20}})
        assert _run(store, fake) == J.AWAITING
        assert store.approve(job["id"], ME, run_bolta=False)
        assert store.get(job["id"])["status"] == J.DONE and fake.calls["bolta"] == 0

    def test_auto_under_limit_and_none_mode(self, tmp_path):
        fake = Fake(emp={A: 50, B: 50}, bolta={A: detail(), B: detail("라마바")})
        store, job = _job(tmp_path, fake, {"criteria": {"min_employees": 20},
                                           "bolta_mode": "auto", "auto_limit": 1000})
        assert _run(store, fake) == J.DONE and fake.calls["bolta"] == 2
        store, job = _job(tmp_path / "x", fake, {"bolta_mode": "auto", "auto_limit": 100,
                                                 "criteria": {"min_employees": 20}})
        assert _run(store, fake) == J.AWAITING   # 한도보다 비싸면 확인을 기다린다
        store, job = _job(tmp_path / "y", fake, {"bolta_mode": "none", "criteria": {"min_employees": 20}})
        assert _run(store, fake) == J.DONE and fake.calls["bolta"] == 2

    def test_balance_pauses_and_restart_clears_state(self, tmp_path):
        fake = Fake(emp={A: 50, B: 50}, bolta={A: detail(), B: detail("라마바")})
        store, job = _job(tmp_path, fake, {"criteria": {"min_employees": 20},
                                           "bolta_mode": "auto", "auto_limit": 1000})
        fake.fail_bolta = (1, InsufficientBalance("볼타 포인트 잔액이 부족합니다"))
        assert _run(store, fake) == J.PAUSED
        meta = store.get(job["id"])
        assert "잔액" in meta["stop_reason"] and meta["counts"]["cost"] == 90
        fake.fail_bolta = None
        assert store.requeue(job["id"], ME) and _run(store, fake) == J.DONE
        assert fake.calls["bolta"] == 2
        assert store.restart(job["id"], ME)
        import os
        assert not os.path.exists(store.state_path(job["id"]))
        assert "approved" not in store.get(job["id"])

    def test_mock_sources_run_end_to_end(self, tmp_path, monkeypatch):
        monkeypatch.setenv("MOCK_MODE", "1")
        rows = [[f"회사{i}", brn(2000 + i), ""] for i in range(40)]
        store, job = _job(tmp_path, None, {"criteria": {"min_employees": 20, "min_revenue_eok": 10},
                                           "bolta_mode": "auto", "auto_limit": 10_000_000}, rows=rows)
        assert run_job(store, store.claim_next(), {}) == J.DONE
        c = store.get(job["id"])["counts"]
        assert c["total"] == 40 and c["passed"] + c["필터제외"] == 40 and c["passed"] > 0

    def test_keys_never_reach_logs(self, tmp_path, monkeypatch):
        monkeypatch.setenv("COMMON_KEY", "SECRET-COMMON-KEY-123")
        fake = Fake(emp={A: 50})
        src = fake.src()

        def boom(b, kind="2"):
            raise RuntimeError("GET https://apis.data.go.kr/x?serviceKey=SECRET-COMMON-KEY-123 failed")
        src.comwel.lookup = boom
        store, job = _job(tmp_path, fake, {"criteria": {"min_employees": 20}})
        assert run_job(store, store.claim_next(), {}, sources=src) == J.ERROR
        text = Path(store.log_path(job["id"])).read_text("utf-8") + store.get(job["id"])["error"]
        assert "SECRET-COMMON-KEY-123" not in text


class TestCacheAndMonthlyLimit:
    def test_second_job_reuses_lookups_for_free(self, tmp_path):
        fake = Fake(emp={A: 50, B: 50}, bolta={A: detail(), B: detail("라마바")})
        opts = {"criteria": {"min_employees": 20}, "bolta_mode": "auto", "auto_limit": 1000}
        rows = [["가나다", A, ""], ["라마바", B, ""]]
        store, job = _job(tmp_path, fake, opts, rows=rows)
        assert _run(store, fake) == J.DONE
        assert store.get(job["id"])["counts"]["cost"] == 180 and store.month_spend() == 180
        job2 = store.create(name="b.xlsx", input_bytes=_xlsx(tmp_path, rows), owner_email=ME,
                            options=dict(opts, engine="v2"))
        assert _run(store, fake) == J.DONE
        c = store.get(job2["id"])["counts"]
        assert c["success"] == 2 and c["cost"] == 0 and c["cached"] == 2
        assert fake.calls == {"comwel": 2, "nps": 0, "fsc": 0, "bolta": 2}   # 두 번째 작업은 호출 없음
        assert store.month_spend() == 180

    def test_errors_are_not_cached(self, tmp_path):
        from nice_bizline.app.sources.cache import Cached, LookupCache
        n = {"c": 0}

        class S:
            def lookup(self, b):
                n["c"] += 1
                if n["c"] == 1:
                    raise RuntimeError("일시 오류")
                return None
        c = Cached(S(), LookupCache(str(tmp_path / "c.db")), "x", ("lookup",))
        with pytest.raises(RuntimeError):
            c.lookup(A)
        assert c.lookup(A) is None and not c.last_cached
        assert c.lookup(A) is None and c.last_cached and n["c"] == 2   # "없음"도 보관

    def test_monthly_limit_pauses(self, tmp_path, monkeypatch):
        monkeypatch.setenv("BOLTA_MONTHLY_LIMIT", "100")
        fake = Fake(emp={A: 50, B: 50}, bolta={A: detail(), B: detail("라마바")})
        store, job = _job(tmp_path, fake, {"criteria": {"min_employees": 20}, "bolta_mode": "auto",
                                           "auto_limit": 1000}, rows=[["가나다", A, ""], ["라마바", B, ""]])
        assert _run(store, fake) == J.PAUSED
        meta = store.get(job["id"])
        assert "이번 달" in meta["stop_reason"] and meta["counts"]["cost"] == 90
        assert store.month_spend() == 90
