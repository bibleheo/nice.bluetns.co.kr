"""TM 리스트 결과 엑셀 - 결과 / 확인필요 / 제외 / 미발견·오류 / 실행로그 5개 시트."""
from __future__ import annotations

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

from ..core import funnel as F
from ..core.timeutil import now_seoul
from .writer import _data, _header

EOK = 100_000_000
INPUT_FIELDS = ("회사명", "대표자명", "주소", "전화번호")

# (열 이름, 레코드 키, 너비)
RESULT_COLUMNS = [
    ("사업자등록번호", "사업자등록번호", 15), ("상호", "상호", 24), ("대표자", "대표자", 12),
    ("대표번호", "대표번호", 15), ("주소", "주소", 36), ("홈페이지", "홈페이지", 22),
    ("이메일", "이메일", 22), ("업태", "업태", 14), ("종목", "종목", 18),
    ("표준산업분류", "표준산업분류", 24), ("종업원수", "종업원수", 10), ("인원 기준", "인원기준", 10),
    ("매출액(억원)", "매출액", 13), ("영업이익(억원)", "영업이익", 13), ("결산연도", "결산연도", 9),
    ("공공데이터 업종", "공공업종", 22), ("휴폐업상태", "휴폐업상태", 12), ("개업일", "개업일", 12),
    ("법인등록번호", "법인등록번호", 16), ("조회상태", "조회상태", 10), ("조회일시", "조회일시", 18),
    ("비고", "_비고", 36),
]
_MONEY = ("매출액", "영업이익")
_STATUS_FILL = {F.OK: "D9EAD3", F.CHECK: "FFF2CC", F.NOT_FOUND: "FCE5CD", F.ERROR: "F4CCCC",
                "1단계 통과": "DDEBF7"}


def _brn(b: str) -> str:
    return f"{b[:3]}-{b[3:5]}-{b[5:]}" if len(b or "") == 10 else (b or "")


def _eok(v):
    return None if v is None else round(v / EOK, 1)


def _value(rec: dict, key: str):
    if key == "사업자등록번호":
        return _brn(rec.get(key, ""))
    if key in _MONEY:
        return _eok(rec.get(key))
    if key == "_비고":
        return "; ".join(x for x in (rec.get("볼타비고"), rec.get("비고")) if x)
    if key == "조회상태":
        return rec.get(key) or "1단계 통과"
    return rec.get(key)


def _sheet(wb, title: str, headers: list[tuple[str, int]], first: bool = False):
    ws = wb.active if first else wb.create_sheet(title)
    ws.title = title
    for i, (h, w) in enumerate(headers, 1):
        _header(ws.cell(1, i), h)
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
    ws.row_dimensions[1].height = 22
    ws.freeze_panes = "A2"
    return ws


def _write_records(ws, rows: list[tuple[dict, dict]], in_cols: list[str]) -> None:
    for r, (q, rec) in enumerate(rows, 2):
        for c, f in enumerate(in_cols, 1):
            _data(ws.cell(r, c, q.get(f, "")), r)
        for c, (h, key, _) in enumerate(RESULT_COLUMNS, len(in_cols) + 1):
            val = _value(rec, key)
            cell = ws.cell(r, c, "" if val is None else val)
            _data(cell, r)
            if isinstance(val, (int, float)):
                cell.number_format = "#,##0.0" if key in _MONEY else "#,##0"
                cell.alignment = Alignment(horizontal="right", vertical="center")
            if key == "조회상태":
                cell.fill = PatternFill("solid", start_color=_STATUS_FILL.get(str(val), "FFFFFF"))
                cell.alignment = Alignment(horizontal="center", vertical="center")


def criteria_text(cr: F.Criteria) -> str:
    parts = []
    if cr.min_employees is not None:
        parts.append(f"종업원 {cr.min_employees:,}명 이상")
    if cr.min_revenue_eok is not None:
        parts.append(f"매출 {cr.min_revenue_eok:,}억 원 이상")
    text = (" 또는 " if cr.mode == "OR" else " 그리고 ").join(parts)
    if cr.industries:
        word = "만" if cr.industry_mode == "include" else " 제외"
        text += (", " if text else "") + f"업종 {'/'.join(cr.industries)}{word}"
    return text or "조건 없음"


def write_tm_results(path: str, state: dict, criteria: F.Criteria, meta: dict | None = None) -> None:
    meta = meta or {}
    inputs = state.get("inputs", {})
    in_cols = [f for f in INPUT_FIELDS if any((q.get(f) or "") for q in inputs.values())]
    in_heads = [(f"[입력] {f}", 22 if f in ("회사명", "주소") else 13) for f in in_cols]
    heads = in_heads + [(h, w) for h, _, w in RESULT_COLUMNS]

    ok, check, excluded, missing = [], [], [], []
    for brn in state["order"]:
        rec = state["rows"].get(brn)
        if rec is None:
            continue
        q = inputs.get(brn, {})
        if rec.get("판정") == F.EXCLUDED:
            excluded.append((q, rec))
        elif rec.get("조회상태") == F.CHECK:
            check.append((q, rec))
        elif rec.get("조회상태") in (F.NOT_FOUND, F.ERROR):
            missing.append((q, rec))
        else:                       # 성공, 또는 아직 볼타 조회 전(1단계 통과)
            ok.append((q, rec))

    wb = openpyxl.Workbook()
    _write_records(_sheet(wb, "결과", heads, first=True), ok, in_cols)
    _write_records(_sheet(wb, "확인필요", heads), check, in_cols)

    ws = _sheet(wb, "제외", [("회사명", 24), ("사업자등록번호", 15), ("제외 사유", 36), ("종업원수", 10),
                            ("매출액(억원)", 13), ("결산연도", 9), ("공공데이터 업종", 24),
                            ("휴폐업상태", 12), ("비고", 36)])
    for r, (q, rec) in enumerate(excluded, 2):
        vals = [rec.get("회사명", ""), _brn(rec["사업자등록번호"]), rec.get("사유", ""),
                rec.get("종업원수"), _eok(rec.get("매출액")), rec.get("결산연도", ""),
                rec.get("공공업종", ""), rec.get("휴폐업상태", ""), rec.get("비고", "")]
        for c, v in enumerate(vals, 1):
            _data(ws.cell(r, c, "" if v is None else v), r)

    ws = _sheet(wb, "미발견·오류", [("회사명", 24), ("사업자번호", 16), ("상태", 12), ("사유", 44)])
    rows = [(x.get("회사명", ""), (x.get("입력") or {}).get("사업자번호", ""), F.INVALID, x.get("사유", ""))
            for x in state.get("invalid", [])]
    rows += [(rec.get("회사명", ""), _brn(rec["사업자등록번호"]), rec.get("조회상태", ""),
              rec.get("볼타비고", "")) for _, rec in missing]
    for r, vals in enumerate(rows, 2):
        for c, v in enumerate(vals, 1):
            _data(ws.cell(r, c, v), r)

    f = F.funnel_counts(state)
    ws = _sheet(wb, "실행로그", [("항목", 26), ("값", 44)])
    log = [
        ("작성 시각", now_seoul().strftime("%Y-%m-%d %H:%M:%S")),
        ("진행 단계", meta.get("phase_label", "")),
        ("추리는 조건", criteria_text(criteria)),
        ("자료 없는 회사", "제외" if criteria.missing == "exclude" else "통과"),
        ("입력", f["입력"]),
        ("사업자번호 확인", f["번호확인"]),
        ("1단계 처리", f["처리"]),
        ("1단계 통과", f["통과"]),
        ("1단계 제외", f["제외"]),
        ("볼타 조회", len(state.get("stage2", []))),
        ("성공", len([1 for _, r in ok if r.get("조회상태") == F.OK])),
        ("확인필요", len(check)),
        ("미발견·오류", len(missing)),
        ("입력 오류", len(state.get("invalid", []))),
        ("볼타 사용 금액(원)", state.get("cost", 0)),
        ("출처", "국세청, 근로복지공단, 국민연금공단, 금융위원회, 볼타"),
    ]
    for r, (k, v) in enumerate(log, 2):
        ws.cell(r, 1, k).font = Font(size=10, bold=True)
        ws.cell(r, 2, v).alignment = Alignment(horizontal="left")
    wb.save(path)
