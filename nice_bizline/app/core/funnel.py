"""TM 리스트 엔진: 무료 공공데이터로 먼저 추리고(1단계), 통과한 회사만 볼타로 조회한다(2단계).

run_stage1 / run_stage2 는 이벤트를 내보내는 제너레이터다 (기존 pipeline 과 같은 모양).
  {"type": "log", "level": ..., "message": ...}
  {"type": "progress", "current": i, "total": n, "name": 회사명}
상태(state)는 dict 하나로, 호출측이 파일에 저장해 두면 멈춘 곳부터 이어서 돈다.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..sources.base import (InsufficientBalance, NotConfigured, QuotaExceeded, SourceError,
                            digits, valid_brn)
from ..sources.bolta import DETAIL_COST
from .matcher import _norm_company
from .timeutil import now_seoul

PASS, EXCLUDED, INVALID = "통과", "제외", "입력오류"
OK, CHECK, NOT_FOUND, ERROR = "성공", "확인필요", "미발견", "오류"
EOK = 100_000_000


@dataclass
class Criteria:
    min_employees: int | None = None        # 명 이상
    min_revenue_eok: int | None = None      # 억 원 이상
    mode: str = "AND"                       # 종업원·매출 두 조건의 결합: AND | OR
    industries: list[str] = field(default_factory=list)   # 업종 키워드
    industry_mode: str = "include"          # include: 이 업종만 | exclude: 이 업종 제외
    missing: str = "exclude"                # 자료가 없는 회사: exclude | pass
    drop_closed: bool = True                # 휴업·폐업 제외

    @classmethod
    def from_dict(cls, d: dict | None) -> "Criteria":
        d = d or {}
        return cls(
            min_employees=d.get("min_employees") or None,
            min_revenue_eok=d.get("min_revenue_eok") or None,
            mode="OR" if str(d.get("mode", "AND")).upper() == "OR" else "AND",
            industries=[s.strip() for s in (d.get("industries") or []) if str(s).strip()],
            industry_mode="exclude" if d.get("industry_mode") == "exclude" else "include",
            missing="pass" if d.get("missing") == "pass" else "exclude",
            drop_closed=d.get("drop_closed", True) is not False,
        )


@dataclass
class Sources:
    nts: object = None
    comwel: object = None
    nps: object = None
    fsc: object = None
    bolta: object = None


class Stop(Exception):
    """작업을 안전하게 멈춰야 하는 사유 (한도 초과, 잔액 부족, 키 없음)."""

    def __init__(self, reason: str, kind: str = "quota"):
        super().__init__(reason)
        self.reason, self.kind = reason, kind


def new_state() -> dict:
    return {"rows": {}, "order": [], "invalid": [], "nts": {}, "stage2": [], "cost": 0,
            "stage1_done": False}


def _log(level: str, message: str) -> dict:
    return {"type": "log", "level": level, "message": message}


def funnel_counts(state: dict) -> dict:
    """걸러진 모습: 조건별로 몇 곳이 남았는지."""
    rows = [state["rows"][b] for b in state["order"] if b in state["rows"]]
    def left(*reasons):
        return sum(1 for r in rows if not any(x in (r.get("사유") or "") for x in reasons)
                   or r.get("판정") == PASS)
    n = len(state["order"]) + len(state["invalid"])
    return {
        "입력": n,
        "번호확인": len(state["order"]),
        "휴폐업제외후": left("휴업", "폐업", "미등록"),
        "통과": sum(1 for r in rows if r.get("판정") == PASS),
        "제외": sum(1 for r in rows if r.get("판정") == EXCLUDED),
        "처리": len(rows),
    }


# ──────────────────────────────── 1단계 ────────────────────────────────
def run_stage1(companies: list[dict], criteria: Criteria, src: Sources, state: dict,
               stop_check=lambda: False, save=lambda: None, save_every: int = 20):
    # 입력 정리: 사업자번호가 없거나 틀린 행, 중복 번호
    if not state["order"] and not state["invalid"]:
        seen = set()
        for q in companies:
            brn = digits(q.get("사업자번호"))
            name = q.get("회사명", "")
            if not brn:
                state["invalid"].append({"입력": q, "회사명": name, "사유": "사업자번호 없음"})
            elif not valid_brn(brn):
                state["invalid"].append({"입력": q, "회사명": name, "사유": "사업자번호 형식 오류"})
            elif brn in seen:
                state["invalid"].append({"입력": q, "회사명": name, "사유": "중복된 사업자번호"})
            else:
                seen.add(brn)
                state["order"].append(brn)
                state.setdefault("inputs", {})[brn] = q
        if state["invalid"]:
            yield _log("warn", f"사업자번호가 없거나 틀려 처리에서 뺀 행 {len(state['invalid'])}건")

    order, inputs = state["order"], state["inputs"]
    total = len(order)

    # 휴폐업: 한 번에 100건씩 먼저 조회 (가장 싸고 빠르다)
    todo = [b for b in order if b not in state["nts"]]
    if todo and src.nts is not None:
        try:
            for i in range(0, len(todo), 100):
                if stop_check():
                    return
                state["nts"].update(src.nts.check(todo[i:i + 100]))
                for b in todo[i:i + 100]:
                    state["nts"].setdefault(b, {"상태": "미등록", "과세유형": "", "폐업일": ""})
            save()
            yield _log("info", f"휴폐업 확인 {len(todo)}건 (국세청)")
        except (QuotaExceeded, NotConfigured) as e:
            raise Stop(str(e), "config" if isinstance(e, NotConfigured) else "quota") from None
        except SourceError as e:
            yield _log("warn", f"휴폐업 확인 실패: {e} - 상태 확인 없이 진행")

    done_since_save = 0
    for i, brn in enumerate(order, 1):
        if brn in state["rows"]:
            continue
        if stop_check():
            yield _log("warn", "사용자 중단 - 처리분까지 저장합니다.")
            save()
            return
        q = inputs[brn]
        yield {"type": "progress", "current": i, "total": total, "name": q.get("회사명", "")}
        try:
            rec = _judge(brn, q, criteria, src, state["nts"].get(brn))
        except (QuotaExceeded, NotConfigured) as e:
            save()
            raise Stop(str(e), "config" if isinstance(e, NotConfigured) else "quota") from None
        state["rows"][brn] = rec
        done_since_save += 1
        if done_since_save >= save_every:
            save()
            done_since_save = 0
            yield _log("info", f"체크포인트 저장 ({len(state['rows'])}건)")
    state["stage1_done"] = True
    save()
    c = funnel_counts(state)
    yield _log("info", f"1단계 끝 - 입력 {c['입력']}곳 중 통과 {c['통과']}곳, 제외 {c['제외']}곳")


def _judge(brn: str, q: dict, cr: Criteria, src: Sources, nts: dict | None) -> dict:
    rec = {"사업자등록번호": brn, "회사명": q.get("회사명", ""), "판정": PASS, "사유": "", "비고": []}
    if nts:
        rec.update({"휴폐업상태": nts.get("상태", ""), "과세유형": nts.get("과세유형", ""),
                    "폐업일": nts.get("폐업일", "")})
        if cr.drop_closed and nts.get("상태") in ("휴업자", "폐업자", "미등록"):
            return _exclude(rec, {"휴업자": "휴업", "폐업자": "폐업", "미등록": "국세청 미등록"}[nts["상태"]])

    need_emp = cr.min_employees is not None
    need_rev = cr.min_revenue_eok is not None
    need_ind = bool(cr.industries)
    emp_ok = rev_ok = None

    if need_emp or need_ind:
        _fill_headcount(rec, brn, q, src)
    if need_emp:
        emp_ok = _compare(rec.get("종업원수"), cr.min_employees, cr.missing)
    # 앞 조건으로 결론이 나면 매출은 조회하지 않는다 (호출 수 절약)
    skip_rev = need_emp and ((cr.mode == "AND" and emp_ok is False) or (cr.mode == "OR" and emp_ok is True))
    if need_rev and not skip_rev:
        _fill_revenue(rec, brn, q, src)
        rev = rec.get("매출액")
        rev_ok = _compare(None if rev is None else rev / EOK, cr.min_revenue_eok, cr.missing)

    checks = [(emp_ok, "종업원 수", rec.get("종업원수"), "명"),
              (rev_ok, "매출", None if rec.get("매출액") is None else round(rec["매출액"] / EOK, 1), "억 원")]
    active = [c for c in checks if c[0] is not None]
    if active:
        passed = any(c[0] for c in active) if cr.mode == "OR" else all(c[0] for c in active)
        if not passed:
            why = [f"{label} 자료 없음" if val is None else f"{label} 미달 ({val:,}{unit})"
                   for ok, label, val, unit in active if not ok]
            return _exclude(rec, ", ".join(why))

    if need_ind:
        text = rec.get("공공업종") or ""
        if not text:
            if cr.missing == "exclude":
                return _exclude(rec, "업종 자료 없음")
        else:
            hit = any(k in text for k in cr.industries)
            if cr.industry_mode == "include" and not hit:
                return _exclude(rec, f"업종 불일치 ({text})")
            if cr.industry_mode == "exclude" and hit:
                return _exclude(rec, f"제외 업종 ({text})")
    rec["비고"] = "; ".join(rec["비고"])
    return rec


def _exclude(rec: dict, why: str) -> dict:
    rec["판정"], rec["사유"] = EXCLUDED, why
    rec["비고"] = "; ".join(rec["비고"]) if isinstance(rec["비고"], list) else rec["비고"]
    return rec


def _compare(value, minimum, missing: str) -> bool:
    if value is None:
        return missing == "pass"
    return value >= minimum


def _fill_headcount(rec: dict, brn: str, q: dict, src: Sources) -> None:
    """고용보험 인원을 기준으로, 없으면 국민연금 가입자 수로 대신한다."""
    if src.comwel is not None:
        try:
            got = src.comwel.lookup(brn)
            if got:
                rec["고용보험인원"] = got.get("인원")
                rec["공공업종"] = got.get("업종", "")
                if (got.get("사업장수") or 1) > 1:
                    rec["비고"].append(f"사업장 {got['사업장수']}곳 합계")
        except (QuotaExceeded, NotConfigured):
            raise
        except SourceError as e:
            rec["비고"].append(f"고용보험 조회 실패: {e}")
    if rec.get("고용보험인원") is None and src.nps is not None:
        try:
            got = src.nps.lookup(brn, q.get("회사명", ""))
            if got:
                rec["국민연금가입자수"] = got.get("가입자수")
                rec["국민연금기준연월"] = got.get("기준연월", "")
                rec.setdefault("공공업종", got.get("업종", ""))
                if not rec.get("공공업종"):
                    rec["공공업종"] = got.get("업종", "")
        except (QuotaExceeded, NotConfigured):
            raise
        except SourceError as e:
            rec["비고"].append(f"국민연금 조회 실패: {e}")
            if "코드 30" in str(e) or "코드 12" in str(e):
                src.nps = None      # 권한이 없으면 이 작업에서는 더 부르지 않는다 (회사마다 같은 실패 반복 방지)
    emp = rec.get("고용보험인원")
    rec["종업원수"] = emp if emp is not None else rec.get("국민연금가입자수")
    rec["인원기준"] = "고용보험" if emp is not None else ("국민연금" if rec["종업원수"] is not None else "")


def _fill_revenue(rec: dict, brn: str, q: dict, src: Sources) -> None:
    if src.fsc is None:
        return
    try:
        crno = src.fsc.find_crno(brn, q.get("회사명", ""))
        if not crno:
            return
        rec["법인등록번호"] = crno
        got = src.fsc.revenue(crno)
        if got:
            rec.update({"매출액": got.get("매출액"), "영업이익": got.get("영업이익"),
                        "결산연도": got.get("결산연도", "")})
    except (QuotaExceeded, NotConfigured):
        raise
    except SourceError as e:
        rec["비고"] = rec["비고"] + [f"매출 조회 실패: {e}"] if isinstance(rec["비고"], list) else rec["비고"]


# ──────────────────────────────── 2단계 ────────────────────────────────
def passed_brns(state: dict) -> list[str]:
    return [b for b in state["order"] if state["rows"].get(b, {}).get("판정") == PASS]


def estimate_cost(state: dict) -> int:
    """아직 볼타로 조회하지 않은 통과 회사 수 × 90원 (최대치)."""
    return sum(1 for b in passed_brns(state) if b not in state["stage2"]) * DETAIL_COST


def run_stage2(src: Sources, state: dict, stop_check=lambda: False, save=lambda: None,
               save_every: int = 20, max_cost: int | None = None):
    todo = [b for b in passed_brns(state) if b not in state["stage2"]]
    total = len(passed_brns(state))
    done = total - len(todo)
    free = bool(getattr(src.bolta, "test_mode", False))
    since = 0
    for brn in todo:
        if stop_check():
            yield _log("warn", "사용자 중단 - 처리분까지 저장합니다.")
            save()
            return
        if max_cost is not None and state["cost"] + DETAIL_COST > max_cost and not free:
            save()
            raise Stop(f"비용 한도 {max_cost:,}원에 닿았습니다", "budget")
        rec = state["rows"][brn]
        done += 1
        yield {"type": "progress", "current": done, "total": total, "name": rec.get("회사명", "")}
        try:
            got = src.bolta.detail(brn)
        except InsufficientBalance as e:
            save()
            raise Stop(str(e), "balance") from None
        except (QuotaExceeded, NotConfigured) as e:
            save()
            raise Stop(str(e), "config" if isinstance(e, NotConfigured) else "quota") from None
        except SourceError as e:
            rec["조회상태"], rec["볼타비고"] = ERROR, str(e)
            state["stage2"].append(brn)
            continue
        if got is None:
            rec["조회상태"], rec["볼타비고"] = NOT_FOUND, "볼타에 없는 사업자번호"
        else:
            rec.update(got)
            if getattr(src.bolta, "last_cached", False):
                state["cached"] = state.get("cached", 0) + 1     # 보관해 둔 조회 결과 (과금 없음)
            elif not free:
                state["cost"] += DETAIL_COST
            rec["조회상태"], rec["볼타비고"] = _verify(state["inputs"][brn], got)
            rec["조회일시"] = now_seoul().strftime("%Y-%m-%d %H:%M:%S")
        state["stage2"].append(brn)
        since += 1
        if since >= save_every:
            save()
            since = 0
            yield _log("info", f"체크포인트 저장 ({len(state['stage2'])}건)")
    save()
    yield _log("info", f"2단계 끝 - 볼타 조회 {len(state['stage2'])}건, 사용 {state['cost']:,}원")


def _same_masked(a: str, b: str) -> bool:
    """대표자명 비교. 한쪽이 '홍*동'처럼 가려져 있으면 가려지지 않은 글자만 비교한다."""
    a, b = (a or "").replace(" ", ""), (b or "").replace(" ", "")
    if not a or not b:
        return True
    if a in b or b in a:
        return True
    if len(a) != len(b):
        return False
    return all(x == y or x in "*○Ｏ" or y in "*○Ｏ" for x, y in zip(a, b))


def _verify(q: dict, got: dict) -> tuple[str, str]:
    """볼타 결과가 입력과 같은 회사인지 확인. 다르면 확인필요."""
    notes = []
    qn, gn = _norm_company(q.get("회사명")), _norm_company(got.get("상호"))
    if qn and gn and qn != gn and qn not in gn and gn not in qn:
        notes.append(f"상호 다름 (볼타: {got.get('상호')})")
    q_ceo = (q.get("대표자명") or "").strip()
    if q_ceo and not _same_masked(q_ceo, got.get("대표자") or ""):
        notes.append(f"대표자명 다름 (볼타: {got.get('대표자')})")
    if got.get("볼타상태") in ("휴업자", "폐업자"):
        notes.append(f"볼타 기록상 {got['볼타상태']}")
    return (CHECK, "; ".join(notes)) if notes else (OK, "")


def summary_counts(state: dict) -> dict:
    """작업 목록 화면이 쓰는 집계 (기존 키 이름을 그대로 쓴다)."""
    rows = [state["rows"][b] for b in state["order"] if b in state["rows"]]
    by = lambda s: sum(1 for r in rows if r.get("조회상태") == s)       # noqa: E731
    f = funnel_counts(state)
    return {
        "total": f["입력"], "processed": f["처리"] + len(state["invalid"]),
        "success": by(OK), "ambiguous": by(CHECK), "not_found": by(NOT_FOUND),
        "error": by(ERROR) + len(state["invalid"]), "필터제외": f["제외"],
        "passed": f["통과"], "cost": state["cost"], "bolta_done": len(state["stage2"]),
        "cached": state.get("cached", 0),
        "funnel": f,
    }
