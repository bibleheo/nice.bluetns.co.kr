"""서버 모드 UI (nice-web): 작업 목록 · 새 작업 등록 — 디자인 시안 v1 반영.

수집은 이 프로세스가 하지 않는다. nice-worker 가 공유 볼륨의 큐를 보고 실행한다.
그래서 탭을 닫아도, 포털 세션이 끝나도, 재배포돼도 작업은 이어진다.

사용자 식별은 포털 게이트웨이가 넣어 주는 X-Auth-Request-Email 헤더만 믿는다.
비어 있으면 미인증 요청이므로 통과시키지 않는다. 로컬 개발에서만 DEV_FAKE_EMAIL 로 대체.

화면 규칙·문구의 기준: 디자인팀 '상태 규칙 · 화면 문구 · 테마 값' 문서.
주의: Streamlit 마크다운에서 한 줄에 "~" 가 두 번 나오면 취소선이 된다. 범위는 "∼"(U+223C)로 쓴다.
"""
from __future__ import annotations

import datetime as dt
import io
import os
import re
import tempfile
from pathlib import Path

import streamlit as st

from nice_bizline.app.core.timeutil import now_seoul
from nice_bizline.app.excelio.reader import (inspect_columns,
                                             read_company_list)
from nice_bizline.app.server import jobs as J
from nice_bizline.app.web import theme as T
from nice_bizline.app.sources.base import valid_brn

PORTAL_URL = "https://portal.bluetns.co.kr/"
PORTAL_LOGOUT_URL = "https://portal.bluetns.co.kr/logout"
# 포털 심볼: 포털팀이 준 파일을 앱 안에 두고 쓴다 (포털 주소에서 직접 불러오지 않음)
PORTAL_SYMBOL_PATH = Path(__file__).resolve().parent / "static" / "portal-symbol.svg"
APP_NAME = "기업정보 조회"

SEC_PER_COMPANY = 25            # (예전 방식) 회사 1건당 20∼30초의 중간값
SEC_STAGE1 = 2                  # 공공데이터 추리기: 회사 1건당 약 2초 (실제 키로 시험 후 조정)
SEC_STAGE2 = 1                  # 볼타 조회: 회사 1건당 약 1초
BOLTA_COST = 90                 # 볼타 상세 조회 1건(성공) 금액
RETENTION_DAYS = 30
TAB_JOBS, TAB_NEW = "작업 목록", "새 작업 등록"

# ── 상태 규칙표 ──────────────────────────────────────────────────────
STATUS = {
    J.PENDING: dict(label="대기", color="gray", icon=":material/schedule:"),
    J.RUNNING: dict(label="실행 중", color="blue", icon=":material/sync:"),
    J.DONE: dict(label="완료", color="green", icon=":material/check_circle:"),
    J.STOPPED: dict(label="안전 정지 · 재개 가능", color="orange", icon=":material/pause_circle:"),
    J.CANCELED: dict(label="취소됨", color="gray", icon=":material/cancel:"),
    J.PAUSED: dict(label="일시정지 · 재개 가능", color="violet", icon=":material/pause:"),
    J.ERROR: dict(label="오류 · 시작 못 함", color="red", icon=":material/error:"),
    J.AWAITING: dict(label="비용 확인 대기", color="orange", icon=":material/payments:"),
}
GROUPS = [
    ("확인이 필요한 작업", (J.AWAITING, J.STOPPED, J.PAUSED, J.ERROR)),
    ("진행 중", (J.RUNNING, J.PENDING)),
    ("끝난 작업", (J.DONE, J.CANCELED)),
]
# worker.py 가 남기는 error 값 기준
INPUT_ERRORS = ("입력 읽기 실패", "입력이 비어 있음")
ADMIN_ERRORS = ("서버 계정 미설정",)

FIELD_USE = {
    "회사명": "조회한 상호와 같은지 확인하는 데 씁니다",
    "사업자번호": "이 번호로 조회합니다",
    "대표자명": "조회한 대표자와 같은지 확인하는 데 씁니다",
    "주소": "결과 엑셀에 그대로 옮깁니다",
}
OPTIONAL_FIELDS = ("대표자명",)


# ──────────────────────────────── 공통 ────────────────────────────────
def current_email() -> str:
    try:
        headers = st.context.headers
    except Exception:
        headers = {}
    email = (headers.get("X-Auth-Request-Email") or "").strip()
    if not email:
        # 로컬 개발 전용. 운영 compose 에는 이 변수를 두지 않는다.
        email = os.environ.get("DEV_FAKE_EMAIL", "").strip()
    return email


def _store() -> J.JobStore:
    return J.JobStore(os.environ.get("DATA_DIR", "/data"))


def _user_id(email: str) -> str:
    return (email or "").split("@")[0]


_MD_SPECIAL = set("\\`*_{}[]()#+-.!|<>:$" + chr(126))


def _md(text) -> str:
    """사용자가 정한 글자(파일명·회사명·아이디)를 마크다운으로 해석되지 않게 이스케이프.
    예: 파일명 "[여기](http://...)" 가 다른 사람 목록에 링크로 보이는 것을 막는다."""
    s = " ".join(str(text or "").split())          # 줄바꿈·연속 공백 제거
    # 주소 모양(http://, www., 이메일)은 자동 링크가 되므로 보이지 않는 공백(U+200B)으로 끊는다
    zw = "\u200b"
    s = re.sub(r"(?i)\b(https?|ftp|mailto)(:)", lambda m: m.group(1) + zw + m.group(2), s)
    s = re.sub(r"(?i)\bwww\.", lambda m: m.group(0)[:3] + zw + ".", s)
    s = s.replace("@", zw + "@")
    return "".join("\\" + ch if ch in _MD_SPECIAL else ch for ch in s)


# ── 숫자·시간 ──
def _is_v2(job: dict) -> bool:
    return (job.get("options") or {}).get("engine") == "v2"


def _in_stage2(job: dict) -> bool:
    return _is_v2(job) and job.get("phase") == "stage2"


def _total(job: dict) -> int:
    """입력 회사 수. 예전 작업은 input_total 이 없어 집계·진행값으로 대신한다.
    볼타 조회 단계에서는 1단계를 통과한 회사 수."""
    if _in_stage2(job):
        return int((job.get("counts") or {}).get("passed") or (job.get("progress") or {}).get("total") or 0)
    return int(job.get("input_total") or (job.get("counts") or {}).get("total")
               or (job.get("progress") or {}).get("total") or 0)


def _done(job: dict) -> int:
    """지금까지 처리한 회사 수."""
    s, c, p = job["status"], job.get("counts") or {}, job.get("progress") or {}
    if s == J.RUNNING:
        return int(p.get("current") or 0)
    if s == J.DONE:
        return _total(job)
    if _in_stage2(job):
        return int(c.get("bolta_done") or p.get("current") or 0)
    if "processed" in c:
        return int(c["processed"])
    return int(p.get("current") or 0)


def _remaining_sec(job: dict) -> int:
    per = SEC_PER_COMPANY if not _is_v2(job) else SEC_STAGE2 if _in_stage2(job) else SEC_STAGE1
    return max(0, _total(job) - _done(job)) * per


def _phase_word(job: dict) -> str:
    if not _is_v2(job):
        return ""
    return {"stage1": "1단계 추리기", "stage2": "2단계 볼타 조회"}.get(job.get("phase") or "stage1", "")


def _won(n: int) -> str:
    return f"{int(n):,}원"


def _human(sec: int) -> str:
    m = int(sec) // 60
    if m < 60:
        return f"약 {max(1, m)}분"
    h = m // 60
    if h < 24:
        return f"약 {h}시간"
    return f"약 {max(1, round(h / 24))}일"


def _day_word(t: dt.datetime) -> str:
    return "오늘" if t.date() == now_seoul().date() else f"{t.month}월 {t.day}일"


def _clock(sec_from_now: int, with_day: bool = True) -> str:
    t = now_seoul() + dt.timedelta(seconds=int(sec_from_now))
    hm = f"{t:%H:%M}"
    if not with_day and t.date() == now_seoul().date():
        return f"{hm}쯤"
    return f"{_day_word(t)} {hm}쯤"


def _parse_ts(s: str | None) -> dt.datetime | None:
    try:
        return dt.datetime.strptime(s or "", "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _registered(job: dict) -> str:
    t = _parse_ts(job.get("created_at"))
    if not t:
        return ""
    day = "오늘" if t.date() == now_seoul().date() else f"{t.month}월 {t.day}일"
    return f"{day} {t:%H:%M} 등록"


def _delete_date(job: dict) -> str:
    t = _parse_ts(job.get("finished_at"))
    if not t:
        return ""
    d = t + dt.timedelta(days=RETENTION_DAYS)
    return f"{d.month}월 {d.day}일"


def _ahead(jobs: list[dict], job: dict) -> list[dict]:
    """이 작업보다 먼저 처리될 작업: 실행 중 + 먼저 등록된 대기 (claim_next 와 같은 순서)."""
    out = [j for j in jobs if j["status"] == J.RUNNING and j["id"] != job["id"]]
    out += [j for j in jobs if j["status"] == J.PENDING and j["id"] < job["id"]]
    return out


def _wait_before(jobs: list[dict], job: dict) -> int:
    return sum(_remaining_sec(j) for j in _ahead(jobs, job))


def _queue_wait(jobs: list[dict]) -> tuple[int, int]:
    """새로 등록하면: (앞에 있는 작업 수, 시작까지 초)."""
    ahead = [j for j in jobs if j["status"] in (J.PENDING, J.RUNNING)]
    return len(ahead), sum(_remaining_sec(j) for j in ahead)


# ──────────────────────────────── 페이지 ────────────────────────────────
def render(cfg: dict) -> None:
    st.html(T.page_css())
    st.html(T.THEME_SCRIPT, unsafe_allow_javascript=True)
    email = current_email()
    if not email:
        _state_box("포털을 통해 접속해 주세요.", "로그인 정보가 없습니다. 포털에서 이 서비스를 다시 열어 주세요.",
                    kind="error")
        st.stop()

    try:
        store = _store()
        jobs = store.list()
    except OSError:
        st.html(header_html(email))
        _state_box("작업 목록을 불러오지 못했습니다.", "서버 저장 공간에 연결할 수 없습니다. 잠시 뒤 다시 시도하고, "
                   "계속되면 관리자에게 알려 주세요.", kind="error")
        st.button("다시 시도", icon=":material/refresh:", type="primary", key="retry_store")
        st.stop()

    flash = st.session_state.pop("_flash", None)
    if flash:
        st.toast(flash[0], icon=flash[1])

    st.html(header_html(email))
    st.html(kpi_html(jobs, email, store.month_spend()))

    # 탭 전환 요청은 탭 위젯을 만들기 전에만 반영할 수 있다
    goto = st.session_state.pop("_goto_tab", None)
    if goto:
        st.session_state["main_tab"] = goto
    tab_jobs, tab_new = st.tabs([TAB_JOBS, TAB_NEW], key="main_tab", on_change="rerun")
    with tab_jobs:
        render_job_list(store, email)
    with tab_new:
        try:
            _render_new_job(store, email)
        except Exception as e:                              # 화면 오류가 앱 전체를 멈추지 않게
            _state_box("이 화면을 그리다 문제가 생겼습니다.", "올린 파일은 저장되지 않았습니다. "
                       "새로 고침한 뒤 다시 올려 주세요.", kind="error")
            st.caption(f"오류 내용: {_md(type(e).__name__)}")
    st.html('<div class="n-foot">작업은 등록 순서대로 1건씩 처리합니다. 탭을 닫아도 서버에서 계속됩니다. '
            f'결과 파일은 {RETENTION_DAYS}일 동안 보관합니다.</div>')


def _state_box(title: str, body: str, kind: str = "info") -> None:
    """빈 상태·오류 상태 공통 상자."""
    icon = {"error": ":material/error:", "empty": ":material/inbox:"}.get(kind, ":material/info:")
    text = f"**{title}**  \n{body}"
    if kind == "error":
        st.error(text, icon=icon)
    else:
        with st.container(border=True):
            st.html(f'<div class="n-state"><div class="t">{title}</div>{body}</div>')


def kpi_html(jobs: list[dict], email: str, month_spend: int) -> str:
    """요약 카드 4개: 진행 중, 확인이 필요한 내 작업, 이번 달 끝난 작업, 이번 달 볼타 사용."""
    run = sum(1 for j in jobs if j["status"] == J.RUNNING)
    wait = sum(1 for j in jobs if j["status"] == J.PENDING)
    attn = sum(1 for j in jobs if j.get("owner_email") == email
               and j["status"] in (J.AWAITING, J.STOPPED, J.PAUSED, J.ERROR))
    month = now_seoul().strftime("%Y-%m")
    done = sum(1 for j in jobs if j["status"] == J.DONE and (j.get("finished_at") or "").startswith(month))

    def card(k, v, small="", cls=""):
        return (f'<div class="n-kpi {cls}"><div class="k">{k}</div>'
                f'<div class="v">{v}{f"<small>{small}</small>" if small else ""}</div></div>')
    return ('<div class="n-kpis">'
            + card("진행 중", f"{run}", f"대기 {wait}")
            + card("확인이 필요한 내 작업", f"{attn}", "건", "attn" if attn else "")
            + card("이번 달 끝난 작업", f"{done}", "건")
            + card("이번 달 볼타 사용", f"{month_spend:,}", "원")
            + "</div>")


def _step(num: int, title: str, hint: str = "", tag: str = "", paid: bool = False) -> None:
    """등록 단계 제목."""
    t = f'<span class="n-tag{" paid" if paid else ""}">{tag}</span>' if tag else ""
    st.html(f'<div class="n-step"><div class="num">{num}</div><div><h3>{title}{t}</h3>'
            + (f"<p>{hint}</p>" if hint else "") + "</div></div>")


def _portal_symbol_img() -> str:
    """포털 심볼 <img>. st.html 의 HTML 정리기가 인라인 <svg> 를 지우므로 data URI 로 넣는다.
    (정적 파일 서빙은 .svg 를 이미지 형식으로 내보내지 않는다.) 서명 메타데이터는 뺀다."""
    import base64
    try:
        svg = PORTAL_SYMBOL_PATH.read_text(encoding="utf-8")
    except OSError:
        return ""
    svg = re.sub(r"<metadata>.*?</metadata>", "", svg, flags=re.S)
    svg = re.sub(r'\s+xmlns:c2pa="[^"]*"', "", svg).strip()
    b64 = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return f'<img src="data:image/svg+xml;base64,{b64}" alt="" width="22" height="22">'


def header_html(email: str = "") -> str:
    """머리말: 왼쪽 '포털로 이동'(포털 공통 규격) + 앱 이름과 한 줄 설명, 오른쪽 사용자·화면 모드·로그아웃.
    같은 탭에서 포털로 이동한다 (새 탭 금지)."""
    import html as _h
    user = (f'<span class="n-email"><b>{_h.escape(email)}</b></span>' if email else "")
    return (
        '<div class="n-top"><div class="n-brand">'
        + f'<a class="n-portal" href="{PORTAL_URL}" target="_self" aria-label="포털로 이동">'
        + _portal_symbol_img() + '<span class="n-portal-text">포털로 이동</span></a>'
        + f'<div style="min-width:0"><h1 class="n-title">{APP_NAME}</h1>'
        + '<p class="n-sub">공공데이터로 큰 회사를 먼저 추리고, 볼타에서 대표번호를 받아 TM 리스트를 만듭니다.</p></div>'
        + '</div><div class="n-user">' + user + T.mode_switch_html()
        + f'<a class="n-link" href="{PORTAL_LOGOUT_URL}" target="_self">로그아웃</a></div></div>'
    )


def _go_to_new_tab() -> None:
    """등록 탭으로 이동. 목록은 fragment 라 앱 전체를 다시 그려야 탭이 바뀐다."""
    st.session_state["_goto_tab"] = TAB_NEW
    st.rerun()


# ──────────────────────────────── 작업 목록 ────────────────────────────────
@st.fragment(run_every="5s")
def render_job_list(store: J.JobStore, email: str) -> None:
    flash = st.session_state.pop("_flash_list", None)
    if flash:
        st.toast(flash[0], icon=flash[1])
    jobs = store.list()
    mine = [j for j in jobs if j.get("owner_email") == email]
    names = {"mine": f"내 작업 {len(mine)}", "all": f"전체 {len(jobs)}"}
    # 선택값은 고정('mine'/'all'), 건수는 표시에만 → 건수가 바뀌어도 선택 유지
    bar_l, bar_r = st.columns([4, 1], vertical_alignment="center")
    with bar_l:
        scope_key = st.segmented_control(
            "보기", ["mine", "all"], default="mine", required=True,
            format_func=lambda k: names[k], label_visibility="collapsed", key="scope") or "mine"
    shown = mine if scope_key == "mine" else jobs
    if shown:
        with bar_r, st.container(horizontal=True, horizontal_alignment="right"):
            if st.button("새 작업 등록", icon=":material/add:", key="bar_new", width="content"):
                _go_to_new_tab()
    st.caption("5초마다 새로 고칩니다.")

    if not shown:
        with st.container(border=True):
            st.html('<div class="n-state"><div class="t">아직 등록한 작업이 없습니다</div>'
                    '회사 명단 엑셀을 올리면 이렇게 진행됩니다.<br>'
                    '<ol class="n-flow"><li>공공데이터로 조건에 맞는 회사만 무료로 추립니다</li>'
                    '<li>추린 결과와 금액을 보고 볼타 조회를 정합니다</li>'
                    '<li>대표번호가 담긴 TM 리스트 엑셀을 받습니다</li></ol></div>')
            _, mid, _ = st.columns([1, 1, 1])
            if mid.button("첫 작업 등록하기", type="primary", icon=":material/upload_file:",
                          key="empty_new", use_container_width=True):
                _go_to_new_tab()
        return

    for title, statuses in GROUPS:
        group = [j for j in shown if j["status"] in statuses]
        if not group:
            continue
        if title == "끝난 작업":
            group.sort(key=lambda j: j["id"], reverse=True)
        else:
            group.sort(key=lambda j: (statuses.index(j["status"]), j["id"]))
        note = {"끝난 작업": f"{RETENTION_DAYS}일 보관", "확인이 필요한 작업": "버튼을 눌러 다음 단계로 진행하세요"}
        st.html(f'<div class="n-group">{title} · {len(group)}<span>{note.get(title, "")}</span></div>')
        key = {"끝난 작업": "grid_done", "확인이 필요한 작업": "grid_attention"}.get(title)
        with st.container(key=key) if key else st.container():
            for job in group:
                _job_row(store, jobs, job, email)

    if scope_key == "all" and any(j.get("owner_email") != email for j in shown):
        st.caption("다른 사람의 작업은 순서 확인용입니다. 취소·재개·결과 받기는 올린 사람만 할 수 있습니다.")


def _job_row(store: J.JobStore, jobs: list[dict], job: dict, email: str) -> None:
    s, jid = job["status"], job["id"]
    mine = job.get("owner_email") == email
    meta = STATUS.get(s, STATUS[J.ERROR])
    cancel_req = ""                       # 멈춤 요청이 걸려 있으면 그 표시 문구
    if s == J.RUNNING:
        cancel_req = ("취소 요청됨" if store.cancel_requested(jid)
                      else "일시정지 요청됨" if store.pause_requested(jid) else "")
    total, done = _total(job), _done(job)
    who = "나" if mine else _md(_user_id(job.get("owner_email", "")))

    with st.container(border=True):
        c1, c2, c3, c4, c5 = st.columns([1.5, 2.3, 2.4, 1.3, 1.4], vertical_alignment="center")
        label = meta["label"]
        if s == J.PENDING:
            label += f" · 앞에 {len(_ahead(jobs, job))}건"
        elif s == J.RUNNING and _phase_word(job):
            label = _phase_word(job)
        with c1:
            st.badge(label, icon=meta["icon"], color=meta["color"])
            if cancel_req:
                st.badge(cancel_req, color="gray")
        c2.markdown(f"**{_md(job['name'])}**  \n:gray[{who} · {_registered(job)}]")

        with c3:
            if s == J.RUNNING and total:
                now_name = _md((job.get("progress") or {}).get("name", ""))
                st.progress(min(1.0, done / total),
                            text=f"{done:,} / {total:,}" + (f" · 지금 {now_name}" if now_name else ""))
            elif s == J.STOPPED and total:
                st.progress(min(1.0, done / total), text=f"{done:,} / {total:,} · 처리분 저장됨")
            elif s in (J.CANCELED, J.PAUSED):
                st.caption(f"{done:,} / {total:,} · 처리분 저장됨")
            elif s == J.AWAITING:
                cc = job.get("counts") or {}
                st.markdown(f"**통과 {cc.get('passed', 0):,}곳** :gray[/ 입력 {cc.get('total', total):,}]  \n"
                            f"볼타 조회 최대 {_won(job.get('cost_estimate', 0))}")
            elif s == J.DONE and _is_v2(job):
                cc = job.get("counts") or {}
                if cc.get("bolta_done"):
                    st.markdown(f"**성공 {cc.get('success', 0):,}건** :gray[/ 입력 {cc.get('total', 0):,} · "
                                f"{_won(cc.get('cost', 0))} 사용]")
                else:
                    st.markdown(f"**통과 {cc.get('passed', 0):,}곳** :gray[/ 입력 {cc.get('total', 0):,} · "
                                "볼타 조회 없음]")
            elif s == J.DONE:
                ok = (job.get("counts") or {}).get("success", 0)
                st.markdown(f"**성공 {ok:,}건** :gray[/ 전체 {total:,}]")
            elif s == J.ERROR:
                st.markdown(f":red[{_error_line(job)}]")
            elif done:                               # 이어서 재개로 다시 기다리는 작업
                st.caption(f"{done:,} / {total:,} · 처리분 저장됨")
            else:
                st.caption(f"회사 {total:,}건" if total else "")

        with c4:
            if s == J.RUNNING:
                rem = _remaining_sec(job)
                st.markdown(f"**{_clock(rem, with_day=False)} 완료**  \n:gray[{_human(rem)} 남음]")
            elif s == J.PENDING:
                st.caption(f"{_human(_wait_before(jobs, job))} 뒤 시작")
            elif s == J.STOPPED:
                t = _parse_ts(job.get("finished_at"))
                stop_at = f"{t:%H:%M} 멈춤  \n" if t else ""
                st.caption(f"{stop_at}재개 시 {_human(_remaining_sec(job))}")
            elif s == J.PAUSED:
                st.caption(f"재개 시 {_human(_remaining_sec(job))}")
            elif s == J.AWAITING:
                st.caption("확인하면 볼타 조회를 시작합니다")
            elif s in (J.DONE, J.CANCELED) and _delete_date(job):
                st.caption(f"{_delete_date(job)} 삭제")

        with c5:
            if not mine:
                st.caption(f"{who} 님의 작업")
            elif cancel_req:
                st.caption(cancel_req)
            else:
                _primary_action(store, jobs, job, email, where="row")

        if mine:
            with st.expander("자세히", expanded=s in (J.RUNNING, J.STOPPED, J.AWAITING)):
                _detail(store, jobs, job, email, cancel_req)


def _error_kind(job: dict) -> str:
    err = job.get("error", "") or ""
    if err.startswith(INPUT_ERRORS):
        return "input"
    if err.startswith(ADMIN_ERRORS):
        return "admin"
    return "runtime"


def _error_line(job: dict) -> str:
    err = (job.get("error", "") or "").strip()
    kind = _error_kind(job)
    if kind == "input":
        if err.startswith("입력이 비어 있음"):
            return "회사 이름이 한 건도 없습니다"
        return "엑셀을 읽지 못했습니다"
    if kind == "admin":
        return "서버 설정 문제로 시작하지 못했습니다"
    return "처리 도중 오류로 멈췄습니다"


def _primary_action(store: J.JobStore, jobs: list[dict], job: dict, email: str, where: str) -> None:
    """상태별 주 버튼 하나. 규칙표의 '주 버튼' 열."""
    s, jid = job["status"], job["id"]
    k = f"{where}_{jid}"
    if s in (J.PENDING, J.RUNNING):
        if st.button("멈춤", icon=":material/pause:", key=f"cancel_{k}"):
            confirm_stop(store, job, email)            # 일시정지 / 취소 / 계속 진행
    elif s == J.AWAITING:
        if st.button("비용 확인", icon=":material/payments:", type="primary", key=f"cost_{k}"):
            confirm_cost(store, job, email)
    elif s in (J.STOPPED, J.PAUSED) or (s == J.ERROR and _error_kind(job) == "runtime"):
        _requeue_button(store, jobs, job, email, key=f"rq_{k}", primary=True)
    elif s == J.ERROR and _error_kind(job) == "input":
        if st.button("새로 등록", icon=":material/upload_file:", type="primary", key=f"new_{k}"):
            _go_to_new_tab()
    elif s == J.ERROR:
        st.caption("관리자에게 문의해 주세요")
    elif s in (J.DONE, J.CANCELED):
        _download_button(store, job, email, key=f"dl_{k}", primary=True)


def _requeue_button(store, jobs, job, email, key: str, primary: bool) -> None:
    if st.button("이어서 재개", icon=":material/play_arrow:",
                 type="primary" if primary else "secondary", key=key):
        if store.requeue(job["id"], email):
            start = _clock(_wait_before(store.list(), job), with_day=False)
            st.session_state["_flash_list"] = (f"이어서 하도록 대기열에 넣었습니다. {start} 다시 시작합니다.",
                                               ":material/play_arrow:")
        st.rerun(scope="fragment")


def _download_button(store: J.JobStore, job: dict, email: str, key: str,
                     primary: bool, label: str = "결과 받기") -> None:
    res = store.result_path(job["id"])
    if not os.path.exists(res):
        st.caption("결과 파일 없음")
        return

    def _read() -> bytes:                       # 누를 때만 읽는다 (큰 파일 대비)
        with open(res, "rb") as f:
            return f.read()

    st.download_button(
        label, data=_read, icon=":material/download:",
        type="primary" if primary else "secondary",
        file_name=(f"{Path(job['name']).stem}_TM리스트.xlsx" if _is_v2(job)
                   else f"{Path(job['name']).stem}_나이스비즈라인결과.xlsx"),
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        key=key, on_click=lambda jid=job["id"]: store.record_download(jid, email))


def _detail(store: J.JobStore, jobs: list[dict], job: dict, email: str, cancel_req: bool) -> None:
    s, jid, c = job["status"], job["id"], job.get("counts") or {}
    total, done = _total(job), _done(job)

    if s == J.PENDING:
        wait = _wait_before(jobs, job)
        st.info(f"**내 차례를 기다리고 있습니다.**  \n{_human(wait)} 뒤 시작, "
                f"{_clock(wait + _remaining_sec(job))} 완료될 예정입니다. 창을 닫아도 됩니다.",
                icon=":material/schedule:")
    elif s == J.RUNNING:
        now_name = _md((job.get("progress") or {}).get("name", ""))
        doing = {"stage1": "공공데이터로 조건에 맞는 회사를 추리고 있습니다.",
                 "stage2": "추린 회사를 볼타에서 조회하고 있습니다."}.get(
            job.get("phase") or "stage1" if _is_v2(job) else "", "서버가 수집하고 있습니다.")
        body = (f"**{doing}**  \n{done:,} / {total:,}"
                + (f" · 지금 {now_name}" if now_name else "")
                + f" · {_clock(_remaining_sec(job))} 완료 예정. 창을 닫아도 계속됩니다.")
        if cancel_req:
            body += f"  \n{cancel_req} · 지금 회사까지 처리하고 멈춥니다."
        st.info(body, icon=":material/sync:")
        if not cancel_req:
            st.caption("\"멈춤\"을 누르면 일시정지하거나 취소할 수 있습니다. 지금 회사까지 처리하고 멈춥니다.")
    elif s == J.AWAITING:
        est = int(job.get("cost_estimate") or 0)
        st.warning(f"**무료 추리기가 끝났습니다. 볼타 조회 비용을 확인해 주세요.**  \n"
                   f"입력 {c.get('total', total):,}곳 중 **{c.get('passed', 0):,}곳**이 조건을 통과했습니다. "
                   f"이 회사들을 볼타에서 조회하면 **최대 {_won(est)}**이 듭니다 (1건 {BOLTA_COST}원, "
                   "볼타에 없는 번호는 과금되지 않습니다).  \n"
                   "확인하기 전에는 비용이 들지 않습니다.", icon=":material/payments:")
        _download_button(store, job, email, key=f"dl_detail_{jid}", primary=False,
                         label="1단계 결과 먼저 받기")
    elif s == J.DONE and _is_v2(job):
        if c.get("bolta_done"):
            st.success(f"**끝났습니다. 바로 쓸 수 있는 TM 리스트 {c.get('success', 0):,}건.**  \n"
                       f"볼타 사용 금액 {_won(c.get('cost', 0))} · 결과 파일은 {_delete_date(job)}에 자동 삭제됩니다.",
                       icon=":material/check_circle:")
        else:
            st.success(f"**끝났습니다. 조건을 통과한 회사 {c.get('passed', 0):,}곳.**  \n"
                       f"볼타 조회는 하지 않았습니다 (대표번호 없음) · 결과 파일은 {_delete_date(job)}에 "
                       "자동 삭제됩니다.", icon=":material/check_circle:")
    elif s == J.DONE:
        st.success(f"**끝났습니다. 쓸 수 있는 결과 {c.get('success', 0):,}건.**  \n"
                   f"결과 파일은 {_delete_date(job)}에 자동 삭제됩니다.",
                   icon=":material/check_circle:")
    elif s == J.STOPPED:
        t = _parse_ts(job.get("finished_at"))
        when = f"{t.month}월 {t.day}일 {t:%H:%M}, " if t else ""
        why = (job.get("stop_reason") or "").strip()
        st.warning(f"**서버가 스스로 멈췄습니다. 취소된 것이 아닙니다.**  \n"
                   f"{when}{why + ' ' if why else ''}안전하게 멈췄습니다. "
                   f"처리한 {done:,}건은 저장되어 있고, 재개하면 {done + 1:,}번째 회사부터 이어서 합니다.",
                   icon=":material/pause_circle:")
        # "이어서 재개"는 줄 오른쪽의 주 버튼 하나만 둔다
        b2, b3 = st.columns([1.5, 4], vertical_alignment="center")
        with b2:
            _download_button(store, job, email, key=f"dl_detail_{jid}", primary=False,
                             label="지금까지 결과 받기")
        auto, wait = J.auto_resume_state(job)
        if auto:
            st.caption(f"서버가 {_human(wait)} 뒤 자동으로 다시 시작합니다." if wait > 60
                       else "서버가 곧 자동으로 다시 시작합니다.")
        elif (job.get("auto_resume") or {}).get("no_progress", 0) >= J.AUTO_RESUME_MAX_NO_PROGRESS:
            st.caption(f"자동 재시작을 {J.AUTO_RESUME_MAX_NO_PROGRESS}번 했지만 한 건도 더 처리하지 못해 "
                       "자동 재시작을 멈췄습니다. 원문 로그를 확인한 뒤 \"이어서 재개\"를 눌러 주세요.")
        start = _clock(_wait_before(jobs, job), with_day=False)
        b3.caption(f"남은 {max(0, total - done):,}건 · {_human(_remaining_sec(job))} · "
                   f"재개하면 {start} 시작 (등록 순서 기준)")
    elif s == J.CANCELED:
        st.info(f"**직접 취소한 작업입니다.**  \n처리한 {done:,}건은 저장되어 있습니다. "
                "필요하면 이어서 할 수 있습니다.", icon=":material/cancel:")
        _requeue_button(store, jobs, job, email, key=f"rq_detail_{jid}", primary=False)
    elif s == J.PAUSED:
        why = (job.get("stop_reason") or "").strip()
        if why:
            st.warning(f"**{why} 멈췄습니다.**  \n"
                       + ("볼타 포인트를 충전한 뒤 " if "잔액" in why else "")
                       + "\"이어서 재개\"를 누르면 멈춘 곳부터 계속합니다. 이미 조회한 회사는 다시 과금되지 않습니다.",
                       icon=":material/pause_circle:")
        else:
            st.info(f"**일시정지한 작업입니다.**  \n처리한 {done:,}건은 저장되어 있습니다. "
                    f"\"이어서 재개\"를 누르면 {done + 1:,}번째 회사부터 계속합니다. "
                    "서버가 스스로 다시 시작하지는 않습니다.", icon=":material/pause:")
        if os.path.exists(store.result_path(jid)):
            _download_button(store, job, email, key=f"dl_detail_{jid}", primary=False,
                             label="지금까지 결과 받기")
    elif s == J.ERROR:
        kind = _error_kind(job)
        err = job.get("error", "") or ""
        if kind == "input" and err.startswith("입력이 비어 있음"):
            msg = "회사 이름이 한 건도 없습니다. 파일을 고쳐 새로 등록해 주세요."
        elif kind == "input":
            msg = ('엑셀을 읽지 못했습니다. 파일이 열리는지, 첫 줄에 "회사명" 열이 있는지 '
                   "확인한 뒤 새로 등록해 주세요.")
        elif kind == "admin":
            msg = "서버 설정 문제로 시작하지 못했습니다. 관리자에게 문의해 주세요."
        else:
            msg = "처리 도중 오류로 멈췄습니다. 처리한 건은 저장되어 있어, 재개하면 이어서 합니다."
        st.error(f"**시작하지 못했습니다:** {msg}" if kind != "runtime" else f"**{msg}**",
                 icon=":material/error:")

    if c and _is_v2(job):
        _counts_v2(job)
    elif c:
        _counts(job)

    # 처음부터 다시 시작: 멈춰 있거나 끝난 작업만 (입력 파일 문제·서버 설정 오류는 제외)
    if s in J.FINISHED and not (s == J.ERROR and _error_kind(job) != "runtime"):
        r1, r2 = st.columns([1.6, 4], vertical_alignment="center")
        if r1.button("처음부터 다시 시작", icon=":material/restart_alt:", key=f"restart_{jid}"):
            confirm_restart(store, job, email)
        r2.caption("진행분을 지우고 1번째 회사부터 다시 합니다."
                   + ("" if _is_v2(job) else " 대조 기준을 바꿀 수 있습니다."))

    st.markdown("**진행 기록**")
    st.markdown(_humanize_log(store.tail_log(jid, 400), start=_parse_ts(job.get("created_at"))))
    with st.expander("원문 로그 보기 (최근 40줄)"):
        st.code(store.tail_log(jid, 40) or "로그 없음", language=None)


def _counts(job: dict) -> None:
    c = job.get("counts") or {}
    a, b = st.columns([1, 2.4], vertical_alignment="center")
    with a:
        st.metric("쓸 수 있는 결과", f"{c.get('success', 0):,}건")
        st.caption('결과 파일 "결과" 시트')
    # 나머지 4개는 어느 시트에서 보는지 바로 읽히도록 한 줄씩
    b.markdown(
        f"**{c.get('ambiguous', 0):,}** 확인필요 · :gray[\"확인필요\" 시트에서 직접 고르기]  \n"
        f"**{c.get('not_found', 0):,}** 미발견 · :gray[\"미발견·오류\" 시트]  \n"
        f"**{c.get('error', 0):,}** 오류 · :gray[\"미발견·오류\" 시트]  \n"
        f"**{c.get('필터제외', 0):,}** 필터 제외 · :gray[조건 미달로 결과에서 뺌]")
    st.caption(f"처리 {_done(job):,}건 / 입력 {_total(job):,}건")


def _counts_v2(job: dict) -> None:
    c = job.get("counts") or {}
    f = c.get("funnel") or {}
    st.markdown(
        f"**걸러진 모습** · 입력 {f.get('입력', 0):,} → 사업자번호 확인 {f.get('번호확인', 0):,} → "
        f"휴폐업 빼고 {f.get('휴폐업제외후', 0):,} → **조건 통과 {f.get('통과', 0):,}**")
    a, b = st.columns([1, 2.4], vertical_alignment="center")
    with a:
        if c.get("bolta_done"):
            st.metric("바로 쓸 수 있는 결과", f"{c.get('success', 0):,}건")
        else:
            st.metric("조건 통과", f"{c.get('passed', 0):,}곳")
        st.caption('결과 파일 "결과" 시트')
    b.markdown(
        f"**{c.get('ambiguous', 0):,}** 확인필요 · :gray[상호·대표자가 입력과 다름, \"확인필요\" 시트]  \n"
        f"**{c.get('필터제외', 0):,}** 제외 · :gray[조건 미달·휴폐업, \"제외\" 시트에 사유]  \n"
        f"**{c.get('not_found', 0) + c.get('error', 0):,}** 미발견·오류 · :gray[번호 오류 포함, \"미발견·오류\" 시트]  \n"
        f"**{_won(c.get('cost', 0))}** 볼타 사용 · :gray[조회 {c.get('bolta_done', 0):,}건"
        + (f", 그중 {c['cached']:,}건은 보관해 둔 결과라 무료" if c.get("cached") else "") + "]")


# ── 로그 → 사람이 읽는 문장 ──
_LOG_RULES = [
    (re.compile(r"작업 시작"), lambda m: "작업 시작"),
    (re.compile(r"휴폐업 확인 (\d+)건"), lambda m: f"휴폐업 확인 {int(m.group(1)):,}건"),
    (re.compile(r"1단계 끝 - (.*)"), lambda m: f"1단계 끝 · {m.group(1)}"),
    (re.compile(r"비용 확인 대기 - (.*)"), lambda m: f"비용 확인 대기 · {m.group(1)}"),
    (re.compile(r"볼타 조회 승인"), lambda m: "볼타 조회 승인"),
    (re.compile(r"볼타 조회 없이"), lambda m: "볼타 조회 없이 1단계 결과로 마침"),
    (re.compile(r"2단계 시작 - (.*)"), lambda m: f"2단계 시작 · {m.group(1)}"),
    (re.compile(r"2단계 끝 - (.*)"), lambda m: f"2단계 끝 · {m.group(1)}"),
    (re.compile(r"멈춤: (.*)"), lambda m: f"멈춤 · {m.group(1)}"),
    (re.compile(r"작업 종료 - 상태 done"), lambda m: "작업 완료"),
    (re.compile(r"자동 재로그인 성공|세션 연장 버튼 없음"), lambda m: "다시 로그인"),
    (re.compile(r"로그인 성공"), lambda m: "NICE BizLINE 로그인"),
    (re.compile(r"세션 연장"), lambda m: "접속 시간 연장"),
    (re.compile(r"재개 시작: (\d+)번째"), lambda m: f"{int(m.group(1)):,}번째 회사부터 이어서 시작"),
    (re.compile(r"체크포인트 저장 \((\d+)건\)"), lambda m: f"{int(m.group(1)):,}건까지 저장"),
    (re.compile(r"연속 (\d+)건 오류"), lambda m: f"연결 오류 {m.group(1)}번 연속 → 안전 정지"),
    (re.compile(r"재로그인이 계속 실패"), lambda m: "다시 로그인 실패 → 안전 정지"),
    (re.compile(r"사용자 중단"), lambda m: "요청으로 멈춤 (일시정지·취소)"),
    (re.compile(r"처음부터 다시 시작"), lambda m: "처음부터 다시 시작 (이전 진행분 삭제)"),
    (re.compile(r"작업 종료 - 상태 done"), lambda m: "작업 완료"),
    (re.compile(r"브라우저 새로 시작"), lambda m: "브라우저 새로 시작"),
]
# 새 로그는 "MM-DD HH:MM:SS", 예전 로그는 "HH:MM:SS" 로 시작한다
_LOG_LINE = re.compile(r"^(?:(\d{2})-(\d{2}) )?(\d{2}:\d{2}):(\d{2})\s+\[\w+\]\s+(.*)$")


def _humanize_log(raw: str, limit: int = 6, start: dt.datetime | None = None) -> str:
    """로그를 '시각 + 문장' 목록으로. 로그에는 시:분:초만 있으므로 날짜는
    등록 시각(start)에서 시작해 시각이 거꾸로 가면 하루를 넘긴 것으로 본다."""
    day = (start or now_seoul()).date()
    prev = ""
    items: list[tuple[dt.date, str, str]] = []
    for line in raw.splitlines():
        m = _LOG_LINE.match(line.strip())
        if not m:
            continue
        mon, dd, hm, ss, msg = m.groups()
        hms = f"{hm}:{ss}"
        if mon:                                   # 날짜가 적힌 줄: 그대로 믿는다
            try:
                d = dt.date(day.year, int(mon), int(dd))
                if d < day - dt.timedelta(days=180):      # 해를 넘긴 경우
                    d = dt.date(day.year + 1, int(mon), int(dd))
                day = d
            except ValueError:
                pass
        elif prev and hms < prev:                 # 예전 줄: 시각이 거꾸로 가면 다음 날로 추정
            day += dt.timedelta(days=1)
        prev = hms
        for rx, fmt in _LOG_RULES:
            mm = rx.search(msg)
            if mm:
                text = fmt(mm)
                # 연속된 같은 문장(예: 접속 시간 연장 반복)은 마지막 것만 남긴다
                if items and items[-1][2] == text:
                    items.pop()
                items.append((day, hm, text))
                break
    items = items[-limit:]
    out, last_day = [], None
    for d, hm, text in items:
        stamp = hm if d == last_day else f"{d.month:02d}/{d.day:02d} {hm}"
        last_day = d
        out.append(f"- :gray[{stamp}] {text}")
    return "\n".join(out) or ":gray[아직 기록이 없습니다.]"


@st.dialog("작업을 멈출까요?")
def confirm_stop(store: J.JobStore, job: dict, email: str) -> None:
    job = store.get(job["id"]) or job            # 목록이 그려진 뒤 바뀐 진행 상황 반영
    running = job["status"] == J.RUNNING
    st.write(("지금 처리 중인 회사까지 마치고 멈춥니다. " if running else "")
             + "처리한 건은 저장되어, 어느 쪽을 골라도 나중에 이어서 할 수 있습니다.")
    st.caption(f"{_md(job['name'])} · {_done(job):,} / {_total(job):,} 처리")
    st.caption("일시정지: 잠깐 세워 둘 때. 목록의 \"확인이 필요한 작업\"에 남습니다.  \n"
               "취소하기: 그만둘 때. \"끝난 작업\"으로 옮겨집니다.")
    a, b, c = st.columns(3)
    if a.button("일시정지", icon=":material/pause:", use_container_width=True, key="dlg_pause"):
        store.request_pause(job["id"], email)
        st.rerun()
    if b.button("취소하기", use_container_width=True, key="dlg_cancel"):
        store.request_cancel(job["id"], email)
        st.rerun()
    # 아무것도 바꾸지 않는 쪽을 주 버튼으로
    if c.button("계속 진행", type="primary", use_container_width=True, key="dlg_keep"):
        st.rerun()


@st.dialog("볼타 조회 비용 확인")
def confirm_cost(store: J.JobStore, job: dict, email: str) -> None:
    job = store.get(job["id"]) or job
    c = job.get("counts") or {}
    est = int(job.get("cost_estimate") or 0)
    st.write(f"조건을 통과한 {c.get('passed', 0):,}곳을 볼타에서 조회합니다. "
             f"1건에 {BOLTA_COST}원, 최대 {_won(est)}이 듭니다.")
    st.caption(f"{_md(job['name'])} · 입력 {c.get('total', 0):,}곳 중 {c.get('passed', 0):,}곳 통과  \n"
               "볼타에 없는 번호는 과금되지 않아 실제 금액은 더 적을 수 있습니다. "
               "조회를 시작한 뒤에도 멈출 수 있고, 조회한 만큼만 과금됩니다.")
    a, b, d = st.columns(3)
    if a.button(f"조회 진행 ({_won(est)})", type="primary", use_container_width=True, key="dlg_cost_go"):
        if store.approve(job["id"], email, run_bolta=True):
            st.session_state["_flash"] = ("볼타 조회를 대기열에 넣었습니다.", ":material/payments:")
        st.rerun()
    if b.button("조회 없이 끝내기", use_container_width=True, key="dlg_cost_skip",
                help="대표번호 없이 1단계 결과(통과한 회사 목록)만 남기고 끝냅니다."):
        store.approve(job["id"], email, run_bolta=False)
        st.rerun()
    if d.button("나중에", use_container_width=True, key="dlg_cost_later"):
        st.rerun()


@st.dialog("처음부터 다시 시작할까요?")
def confirm_restart(store: J.JobStore, job: dict, email: str) -> None:
    job = store.get(job["id"]) or job
    done = _done(job)
    st.write(f"처리한 {done:,}건과 결과 파일을 지우고 1번째 회사부터 다시 합니다. 되돌릴 수 없습니다.")
    if _is_v2(job):
        spent = int((job.get("counts") or {}).get("cost") or 0)
        if spent:
            st.warning(f"이미 볼타에 쓴 {_won(spent)}은 돌아오지 않고, 다시 조회하면 또 과금됩니다. "
                       "지금까지의 결과를 먼저 받아 두세요.")
        a, b = st.columns(2)
        if a.button("처음부터 다시 시작", icon=":material/restart_alt:", use_container_width=True,
                    key="dlg_restart2"):
            store.restart(job["id"], email)
            st.session_state["_flash"] = ("처음부터 다시 하도록 대기열에 넣었습니다.",
                                          ":material/restart_alt:")
            st.rerun()
        if b.button("돌아가기", type="primary", use_container_width=True, key="dlg_back2"):
            st.rerun()
        return
    st.caption(f"{_md(job['name'])} · 입력 {_total(job):,}건"
               + (" · 지금까지의 결과가 필요하면 먼저 받아 두세요." if done else ""))
    try:
        companies = read_company_list(store.input_path(job["id"]))
    except Exception:
        companies = []
    old = job.get("options") or {}
    current = old.get("narrow_fields") if int(old.get("match_version") or 1) >= 2 else None
    narrow = _narrow_options(companies, key="dlg_match", current=current)
    a, b = st.columns(2)
    if a.button("처음부터 다시 시작", icon=":material/restart_alt:", use_container_width=True,
                key="dlg_restart"):
        store.restart(job["id"], email, options=dict(old, narrow_fields=list(narrow), match_version=2))
        st.session_state["_flash"] = ("처음부터 다시 하도록 대기열에 넣었습니다.",
                                      ":material/restart_alt:")
        st.rerun()
    if b.button("돌아가기", type="primary", use_container_width=True, key="dlg_back"):
        st.rerun()


# ──────────────────────────────── 새 작업 등록 ────────────────────────────────
@st.cache_data
def _template_xlsx() -> bytes:
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "회사목록"
    ws.append(["회사명", "사업자번호", "대표자명", "주소"])
    ws.append(["(주)예시회사", "124-81-00998", "홍길동", "경기도 평택시 포승읍 ..."])
    for col, w in zip("ABCD", (24, 16, 12, 36)):
        ws.column_dimensions[col].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _render_new_job(store: J.JobStore, email: str) -> None:
    jobs = store.list()
    up_key = f"upload_{st.session_state.get('_upload_gen', 0)}"
    left, right = st.columns([1.75, 1], gap="large")

    with left:
        _step(1, "회사 명단 엑셀 올리기", "회사명과 사업자번호가 있는 .xlsx 파일 한 개")
        uploaded = st.file_uploader(
            "파일 선택 · 또는 여기에 끌어 놓기 · .xlsx 한 개", type=["xlsx"], key=up_key,
            label_visibility="collapsed")

    if uploaded is None:
        with left:
            _format_guide()
        with right, st.container(key="reg_aside"):
            _time_guide(jobs)
        return

    with left, st.spinner("엑셀을 읽는 중입니다…"):
        tmp = Path(tempfile.gettempdir()) / f"preview_{uploaded.file_id}.xlsx"
        tmp.write_bytes(uploaded.getbuffer())
        try:
            companies = read_company_list(str(tmp))
            columns = inspect_columns(str(tmp))
        except Exception:
            companies, columns = None, None
    if companies is None:
        with left:
            st.error("**엑셀을 읽지 못했습니다.**  \n.xlsx 파일인지, 엑셀에서 열리는지 확인한 뒤 다시 올려 주세요.",
                     icon=":material/error:")
        return
    if not companies:
        with left:
            st.error("**회사 이름이 한 건도 없습니다.**  \n첫 줄이 열 이름이고, 둘째 줄부터 회사가 있는지 확인해 주세요.",
                     icon=":material/error:")
        return

    n_brn = sum(1 for c in companies if valid_brn(c.get("사업자번호")))
    with left:
        _step(2, "이렇게 읽었습니다", f"회사 {len(companies):,}건 · 사업자번호 확인 {n_brn:,}건")
        _column_card(columns, companies)
    if not n_brn:
        with left:
            st.error("**사업자번호가 맞는 행이 한 건도 없습니다.**  \n조회는 사업자번호로 합니다. "
                     "\"사업자번호\" 열을 넣어 다시 올려 주세요.", icon=":material/error:")
        return
    with left:
        if n_brn < len(companies):
            st.caption(f"사업자번호가 없거나 틀린 {len(companies) - n_brn:,}건은 조회하지 않고 "
                       "결과 파일의 \"미발견·오류\" 시트에 남깁니다.")
        _step(3, "추리는 조건", "공공데이터로 조건에 맞는 회사만 남깁니다", tag="무료")
        criteria = _criteria_options()
        _step(4, "볼타 조회", "남은 회사의 대표번호·주소 같은 상세 정보를 받습니다", tag="1건 90원", paid=True)
        bolta_mode, auto_limit = _bolta_options(n_brn)
    with right, st.container(key="reg_aside"):
        st.html('<div class="n-group">등록 전 확인</div>')
        clicked = _register_summary_v2(jobs, len(companies), n_brn, criteria, bolta_mode, auto_limit)
        _time_guide(jobs)
    if clicked:
        n_ahead, wait = _queue_wait(jobs)
        store.create(
            name=uploaded.name, input_bytes=bytes(uploaded.getbuffer()),
            owner_email=email, input_total=len(companies),
            options={"engine": "v2", "criteria": criteria, "bolta_mode": bolta_mode,
                     "auto_limit": auto_limit},
        )
        st.session_state["_flash"] = (f"작업을 등록했습니다. {_clock(wait, with_day=False)} 시작합니다.",
                                      ":material/check_circle:")
        st.session_state["_upload_gen"] = st.session_state.get("_upload_gen", 0) + 1
        st.session_state["_goto_tab"] = TAB_JOBS
        st.rerun()


def _format_guide() -> None:
    with st.container(border=True):
        a, b = st.columns([3, 1.3], vertical_alignment="center")
        a.markdown("**이런 엑셀을 올려 주세요**")
        b.download_button("예시 양식 받기", data=_template_xlsx(), icon=":material/download:",
                          file_name="회사목록_예시양식.xlsx", key="tpl_dl",
                          mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        cols = st.columns(4)
        cols[0].markdown("**회사명**  \n:blue[꼭 필요 · 1열]")
        cols[1].markdown("**사업자번호**  \n:blue[꼭 필요]")
        cols[2].markdown("**대표자명**  \n:gray[있으면 더 정확]")
        cols[3].markdown("**주소**  \n:gray[선택]")
        st.caption("첫 줄은 열 이름이어야 합니다. 조회는 사업자번호로 합니다. "
                   "회사명·대표자명은 조회 결과가 같은 회사인지 확인하는 데 씁니다.")


def _thin_rule() -> None:
    """카드 안 구분선. st.divider 는 위아래 여백이 커서 카드 안에 빈 줄이 생긴다."""
    st.html('<hr class="n-hr">')


def _time_guide(jobs: list[dict]) -> None:
    n_ahead, wait = _queue_wait(jobs)
    with st.container(border=True):
        st.markdown("**얼마나 걸리나요?**")
        st.markdown(f"추리기는 회사 1건당 약 {SEC_STAGE1}초  \n:gray[1,000건] {_human(1000 * SEC_STAGE1)}  \n"
                    f":gray[10,000건] {_human(10000 * SEC_STAGE1)}  \n"
                    f"볼타 조회는 1건당 약 {SEC_STAGE2}초")
        _thin_rule()
        st.markdown(f"**비용은 얼마인가요?**  \n추리기는 무료  \n볼타 조회는 1건 {BOLTA_COST}원  \n"
                    ":gray[조건을 통과한 회사만 조회합니다]")
        _thin_rule()
        n_run = sum(1 for j in jobs if j["status"] == J.RUNNING)
        n_wait = sum(1 for j in jobs if j["status"] == J.PENDING)
        if n_ahead:
            st.markdown(f"지금 앞에 {n_ahead}건 (실행 중 {n_run} · 대기 {n_wait}) · "
                        f"새 작업은 {_human(wait)} 뒤 시작")
        else:
            st.markdown("지금 앞에 0건 · 새 작업은 바로 시작")
        st.caption(f"결과 파일은 {RETENTION_DAYS}일 동안 보관됩니다.")


def _column_card(columns: list[dict], companies: list[dict]) -> set[str]:
    """열 인식 결과를 보여 주고, 실제로 쓰는 표준 필드 집합을 돌려준다."""
    used: set[str] = set()
    with st.container(border=True):
        for col in columns:
            field = col["field"]
            orig = col["original"]
            if field in FIELD_USE:
                used.add(field)
                note = FIELD_USE[field]
                if col.get("guessed"):
                    note = "열 이름을 못 찾아 1열을 회사명으로 봤습니다"
                elif col.get("renamed"):
                    note = "이름이 달라 자동으로 맞췄습니다"
                st.markdown(f'엑셀 열 "{orig}" → :material/check: **{field}** :gray[{note}]')
            else:
                st.markdown(f'엑셀 열 "{orig}" → :gray[사용 안 함]')
        missing = [f for f in OPTIONAL_FIELDS if f not in used]
        for f in missing:
            st.caption(f"{f} 열은 없습니다. 있으면 조회 결과가 같은 회사인지 더 정확히 확인합니다.")

        n = min(3, len(companies))
        st.markdown(f"**첫 {n}건 미리보기**")
        # 미리보기는 실제로 쓰는 열만 (사용 안 하는 열은 위 목록에서 이미 안내)
        show = [f for f in ("회사명", "대표자명", "주소", "사업자번호")
                if f in used and any(c.get(f) for c in companies[:n])]
        st.html(T.table_html(show, [{k: c.get(k, "") for k in show} for c in companies[:n]]))
        st.caption('열을 잘못 읽었다면 열 이름을 "회사명 / 사업자번호 / 대표자명 / 주소"로 고쳐 다시 올려 주세요.')
    return used


def _narrow_options(companies: list[dict], key: str = "srv_match",
                    current: list | None = None) -> list[str]:
    """대조 기준 선택. 돌려주는 목록: 대조에 쓸 열 이름 (빈 목록 = 회사명만).
    current: 이미 정해 둔 기준이 있으면 그것을 기본 선택으로 보여 준다."""
    has = {f: any((c.get(f) or "").strip() for c in companies)
           for f in ("대표자명", "사업자번호", "주소")}
    choices: dict[str, list[str]] = {"회사명만": []}
    if has["대표자명"]:
        choices["회사명 + 대표자명"] = ["대표자명"]
    if has["사업자번호"]:
        choices["회사명 + 사업자번호"] = ["사업자번호"]
    if has["대표자명"] and has["사업자번호"]:
        choices["회사명 + 대표자명 + 사업자번호"] = ["대표자명", "사업자번호"]
    default = ("회사명 + 사업자번호" if has["사업자번호"]
               else "회사명 + 대표자명" if has["대표자명"] else "회사명만")
    addr_default = None
    if current is not None:
        want = [f for f in ("대표자명", "사업자번호") if f in current]
        for label, fields in choices.items():
            if fields == want:
                default = label
        addr_default = "주소" in current
    with st.container(border=True):
        st.markdown("**대조 기준** · 엑셀의 어느 값이 NICE와 같아야 같은 회사로 볼지")
        labels = list(choices)
        pick = st.radio("대조 기준", labels, index=labels.index(default),
                        label_visibility="collapsed", key=key)
        narrow = list(choices[pick])
        if "사업자번호" in narrow:
            st.caption("사업자번호가 같은 회사 1곳만 결과에 담습니다. 이름 검색에 안 나오면 사업자번호로 "
                       "다시 검색합니다. 번호가 같은 회사가 없으면 \"미발견\"으로 남깁니다.")
            if "대표자명" in narrow:
                st.caption("사업자번호가 같아도 대표자명이 다르면 \"확인필요\"로 남깁니다.")
        elif "대표자명" in narrow:
            st.caption("이름이 같은 회사 중 대표자명이 같은 곳만 결과에 담습니다.")
        else:
            st.caption("이름이 같은 회사를 모두 결과에 담습니다.")
        if len(choices) > 1:
            st.caption("고른 값이 비어 있는 행은 그 값을 빼고 대조합니다.")
        if has["주소"]:
            if st.checkbox("주소(지역)가 같은 회사만 남기기",
                           value=("사업자번호" not in narrow) if addr_default is None else addr_default,
                           key=f"{key}_주소",
                           help="이름으로 대조할 때 시·군까지 같은 곳만 남깁니다. "
                                "사업자번호로 확정된 회사에는 적용하지 않습니다."):
                narrow.append("주소")
    return narrow


def _criteria_options() -> dict:
    """1단계(무료)에서 회사를 추리는 조건."""
    with st.container(border=True):
        c1, c2 = st.columns(2)
        with c1:
            use_emp = st.checkbox("종업원 수", value=True, key="v2_use_emp")
            min_emp = st.number_input("종업원 (명 이상)", min_value=1, value=20,
                                      disabled=not use_emp, key="v2_min_emp")
        with c2:
            use_rev = st.checkbox("매출액", value=True, key="v2_use_rev")
            min_rev = st.number_input("매출액 (억 원 이상)", min_value=1, value=10,
                                      disabled=not use_rev, key="v2_min_rev")
        mode = "AND"
        if use_emp and use_rev:
            pick = st.radio("두 조건을", ["모두 충족", "하나만 충족"], horizontal=True, key="v2_mode")
            mode = "OR" if pick == "하나만 충족" else "AND"
        raw = st.text_input("업종 (선택) · 쉼표로 여러 개", key="v2_ind",
                            placeholder="예: 소프트웨어, 제조")
        industries = [x.strip() for x in raw.replace("，", ",").split(",") if x.strip()]
        ind_mode = "include"
        if industries:
            pick = st.radio("업종 조건", ["이 업종만 남기기", "이 업종은 빼기"], horizontal=True,
                            label_visibility="collapsed", key="v2_ind_mode")
            ind_mode = "exclude" if pick == "이 업종은 빼기" else "include"
        miss = st.radio("자료가 없는 회사", ["제외 (권장)", "통과시키기"], horizontal=True, key="v2_missing")
        st.caption("매출은 외부감사를 받는 법인 위주로만 공개되어, 작은 회사는 자료가 없는 일이 많습니다.")
        st.caption("휴업·폐업한 회사는 항상 뺍니다. 종업원 수는 고용보험 기준이고, 없으면 국민연금 가입자 수로 "
                   "봅니다. 빠진 회사와 사유는 결과 파일의 \"제외\" 시트에 남습니다.")
    return {"min_employees": int(min_emp) if use_emp else None,
            "min_revenue_eok": int(min_rev) if use_rev else None,
            "mode": mode, "industries": industries, "industry_mode": ind_mode,
            "missing": "pass" if miss == "통과시키기" else "exclude"}


def _bolta_options(n: int) -> tuple[str, int]:
    """2단계(유료) 진행 방식. (mode, auto_limit)"""
    labels = {"confirm": "추린 결과와 금액을 보고 정하기 (권장)",
              "auto": "정한 금액 이하면 바로 조회하기",
              "none": "조회하지 않기 (추린 목록만 받기)"}
    with st.container(border=True):
        mode = st.radio("볼타 조회", list(labels), format_func=lambda k: labels[k],
                        label_visibility="collapsed", key="v2_bolta_mode")
        limit = 0
        if mode == "auto":
            limit = int(st.number_input("이 금액 이하면 바로 조회 (원)", min_value=0, value=50_000,
                                        step=10_000, key="v2_auto_limit"))
            st.caption(f"{_won(limit)}이면 {limit // BOLTA_COST:,}곳까지입니다. 넘으면 확인을 기다립니다.")
        if mode != "none":
            st.caption(f"볼타 조회는 1건 {BOLTA_COST}원이고, 조건을 통과한 회사만 조회합니다. "
                       f"올린 {n:,}곳이 모두 통과해도 최대 {_won(n * BOLTA_COST)}입니다.")
        else:
            st.caption("대표번호·주소 같은 상세 정보는 들어가지 않습니다. 나중에 볼타 조회만 따로 할 수는 없습니다.")
    return mode, limit


def _register_summary_v2(jobs: list[dict], n: int, n_brn: int, criteria: dict, mode: str,
                         limit: int) -> bool:
    from nice_bizline.app.core.funnel import Criteria
    from nice_bizline.app.excelio.writer_v2 import criteria_text
    n_ahead, wait = _queue_wait(jobs)
    run = n_brn * SEC_STAGE1
    how = {"confirm": "추린 뒤 금액을 확인하고 진행", "auto": f"{_won(limit)} 이하면 바로 진행",
           "none": "조회 안 함"}[mode]
    with st.container(border=True):
        st.markdown(
            f"회사 · **{n:,}건** :gray[(사업자번호 확인 {n_brn:,}건)]  \n"
            f"추리는 조건 · {criteria_text(Criteria.from_dict(criteria))}  \n"
            f"자료 없는 회사 · {'제외' if criteria['missing'] == 'exclude' else '통과'}  \n"
            f"볼타 조회 · {how}"
            + ("" if mode == "none" else f"  \n볼타 비용 · 최대 {_won(n_brn * BOLTA_COST)} :gray[(모두 통과할 때)]"))
        _thin_rule()
        start = _clock(wait) + (f" · 앞에 {n_ahead}건" if n_ahead else "")
        st.markdown(f"시작 · {start}  \n추리기 소요 · {_human(run)}  \n**추리기 완료 · {_clock(wait + run)}**")
        clicked = st.button("작업 등록", type="primary", use_container_width=True, key="register")
        st.caption('등록 후 창을 닫아도 됩니다. 진행은 "작업 목록"에서 확인하세요.')
    return clicked


def _result_filter_options() -> dict | None:
    with st.container(border=True):
        st.markdown("**결과에 남길 회사 조건 (선택)**")
        c1, c2 = st.columns(2)
        with c1:
            use_emp = st.checkbox("종업원 수 조건", value=False, key="srv_use_emp")
            min_emp = st.number_input("종업원 (명 이상)", min_value=1, value=20,
                                      disabled=not use_emp, key="srv_min_emp")
        with c2:
            use_sales = st.checkbox("매출액 조건", value=False, key="srv_use_sales")
            min_sales = st.number_input("매출액 (억원 이상)", min_value=1, value=10,
                                        disabled=not use_sales, key="srv_min_sales")
        mode = "AND"
        if use_emp and use_sales:
            pick = st.radio("두 조건을", ["모두 충족", "하나만 충족"], horizontal=True, key="srv_mode")
            mode = "OR" if pick == "하나만 충족" else "AND"
        st.caption('조건에 못 미친 회사는 결과 시트에서 빠지고 "필터 제외"로 세어집니다. '
                   '둘 다 켜면 "모두 충족 / 하나만 충족"을 고릅니다.')
    if not (use_emp or use_sales):
        return None
    rf: dict = {"mode": mode}
    if use_emp:
        rf["min_employees"] = int(min_emp)
    if use_sales:
        rf["min_sales"] = int(min_sales) * 100      # 억원 → 백만원
    return rf


def _with_ro(word: str) -> str:
    """조사 '로/으로' 붙이기: 주소로, 대표자명으로 (받침 ㄹ 은 '로')."""
    if not word:
        return word
    ch = ord(word[-1]) - 0xAC00
    if not (0 <= ch < 11172):
        return word + "(으)로"
    jong = ch % 28
    return word + ("으로" if jong not in (0, 8) else "로")


def _register_summary(jobs: list[dict], n: int, used_cols: list[str], narrow: list[str],
                      result_filter: dict | None) -> bool:
    n_ahead, wait = _queue_wait(jobs)
    run = n * SEC_PER_COMPANY
    if result_filter:
        parts = []
        if "min_employees" in result_filter:
            parts.append(f"종업원 {result_filter['min_employees']:,}명 이상")
        if "min_sales" in result_filter:
            parts.append(f"매출액 {result_filter['min_sales'] // 100:,}억원 이상")
        joiner = " 그리고 " if result_filter.get("mode") == "AND" else " 또는 "
        cond = joiner.join(parts)
    else:
        cond = "없음"
    with st.container(border=True):
        st.markdown(
            f"회사 · **{n:,}건**  \n"
            f"사용하는 열 · {', '.join(used_cols)}  \n"
            f"대조 기준 · {' + '.join(['회사명'] + [f for f in narrow if f != '주소'])}"
            f"{' · 주소(지역) 일치' if '주소' in narrow else ''}  \n"
            f"결과 조건 · {cond}")
        _thin_rule()
        start = _clock(wait) + (f" · 앞에 {n_ahead}건" if n_ahead else "")
        st.markdown(f"시작 · {start}  \n소요 · {_human(run)}  \n**완료 · {_clock(wait + run)}**")
        clicked = st.button("작업 등록", type="primary", use_container_width=True, key="register")
        st.caption('등록 후 창을 닫아도 됩니다. 진행은 "작업 목록"에서 확인하세요.')
    return clicked
