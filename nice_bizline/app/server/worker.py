"""nice-worker: 공유 볼륨의 작업 큐를 하나씩 실행하는 데몬.

  python -m nice_bizline.app.server.worker

환경변수:
  DATA_DIR          작업 큐 루트 (기본 /data)
  COMMON_KEY        공공데이터포털 공통 인증키 (env_file 로만 주입; 코드·로그에 남기지 않음)
  BOLTA_API_KEY     볼타 API 키 (test_ 로 시작하면 시험 키, 과금 없음)
  BOLTA_JOB_LIMIT   작업 한 건이 볼타에 쓸 수 있는 최대 금액(원). 0 이면 한도 없음
  BOLTA_MONTHLY_LIMIT  한 달 동안 볼타에 쓸 수 있는 최대 금액(원). 0 이면 한도 없음
  CACHE_DAYS        조회 결과 보관 일수 (기본 30, 0 이면 끔). BOLTA_CACHE=0 이면 볼타 결과는 보관 안 함
  NICE_ID, NICE_PW  (예전 방식) 나이스비즈라인 계정
  MOCK_MODE=1       사이트 접속 없이 MockCollector 로 실행 (시험용)
  RETENTION_DAYS    끝난 작업 보관 일수 (기본 30)
  DEBUG_RETENTION_DAYS  debug/ 스크린샷 보관 일수 (기본 7)
  POLL_SEC          큐 폴링 간격 초 (기본 5)

동작:
- 시작 시 running 으로 남은(죽은) 작업을 pending 으로 되돌려 체크포인트부터 재개
- 작업은 전체에서 한 번에 하나만 실행 (NICE 계정 동시접속 1명)
- 화면(nice-web)의 취소 요청(cancel 플래그)은 pipeline stop_check 로 안전 정지
- 하루 한 번 보관 기간 지난 작업·스크린샷 삭제
"""
from __future__ import annotations

import logging
import os
import sys
import time
import traceback
from pathlib import Path

import yaml

from ..core.collector import MockCollector, NiceBizlineCollector
from ..core.pipeline import PipelineOptions, PipelineState, run_pipeline
from ..core.redact import redact
from ..core.timeutil import now_seoul
from ..excelio.reader import read_company_list
from ..excelio.writer import write_results
from . import jobs as J

log = logging.getLogger("nice-worker")

_ROOT = Path(__file__).resolve().parents[2]       # nice_bizline/
CONFIG_PATH = _ROOT / "config.yaml"


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _load_cfg() -> dict:
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


def run_job(store: J.JobStore, job: dict, cfg: dict, collector=None, sources=None) -> str:
    """작업 하나 실행. 최종 상태 문자열을 반환."""
    if (job.get("options") or {}).get("engine") == "v2":
        return run_job_v2(store, job, sources=sources)
    job_id = job["id"]
    inp = store.input_path(job_id)
    opts_in = job.get("options") or {}

    def say(level: str, msg: str) -> None:
        # 날짜까지 남긴다: 며칠 걸리는 작업은 시각만으로는 언제 일인지 알 수 없다
        store.append_log(job_id, f"{now_seoul().strftime('%m-%d %H:%M:%S')}  [{level}] {redact(msg)}")

    try:
        companies = read_company_list(inp)
    except Exception as e:
        say("error", f"입력 엑셀 읽기 실패: {e}")
        store.finish(job_id, J.ERROR, error=redact(f"입력 읽기 실패: {e}"))
        return J.ERROR
    if not companies:
        store.finish(job_id, J.ERROR, error="입력이 비어 있음")
        return J.ERROR
    store.set_input_total(job_id, len(companies))     # 예전 작업 보정

    mock = os.environ.get("MOCK_MODE") == "1"
    if collector is None:
        collector = MockCollector(cfg) if mock else NiceBizlineCollector(cfg)
    user_id = "mock" if mock else os.environ.get("NICE_ID", "")
    password = "mock" if mock else os.environ.get("NICE_PW", "")
    if not mock and not (user_id and password):
        say("error", "NICE_ID/NICE_PW 환경변수가 없습니다 (env_file 확인)")
        store.finish(job_id, J.ERROR, error="서버 계정 미설정")
        return J.ERROR

    opts = PipelineOptions(
        user_id=user_id, password=password, companies=companies,
        finance_years=1, input_path=inp,
        resume=True,                                   # 재배포 후에도 멈춘 지점부터
        checkpoint_every=10,
        narrow_fields=_match_fields(opts_in),
        result_filter=opts_in.get("result_filter"),
    )
    state = PipelineState()
    say("info", f"작업 시작 - {len(companies)}건, 소유자 {job.get('owner_email', '')}")

    # 컨테이너 stdout(docker compose logs)에도 운영자가 볼 핵심 이벤트를 남긴다.
    # 계정 ID·비밀번호는 어떤 메시지에도 포함되지 않는다.
    _STDOUT_MARKERS = ("로그인 성공", "자동 재로그인", "재로그인 실패", "세션 연장",
                       "재개 시작", "체크포인트 로드", "처리 확인", "안전 정지", "사용자 중단")
    progress_every = _env_int("LOG_EVERY", 10)
    tag = f"[{job_id}]"
    last_progress_save = 0.0
    last_error_msg = ""
    try:
        for ev in run_pipeline(collector, cfg, opts, state,
                               stop_check=lambda: store.stop_requested(job_id)):
            t = ev.get("type")
            if t == "log":
                msg = redact(ev["message"])
                say(ev["level"], msg)
                if ev["level"] == "error":
                    last_error_msg = msg
                if ev["level"] == "error" or any(m in msg for m in _STDOUT_MARKERS):
                    (log.error if ev["level"] == "error" else log.info)("%s %s", tag, msg)
            elif t == "progress":
                cur, total = ev["current"], ev["total"]
                # job.json 갱신은 2초에 한 번으로 제한 (디스크 부담 완화)
                if time.time() - last_progress_save > 2:
                    store.update_progress(job_id, cur, total, ev["name"])
                    last_progress_save = time.time()
                # N건마다 진행 상황을 stdout 에 요약
                if progress_every and cur % progress_every == 0:
                    c = _live_counts(state)
                    log.info("%s 진행 %d/%d  성공 %d · 미발견 %d · 확인필요 %d · 오류 %d · 필터제외 %d",
                             tag, cur, total, c["성공"], c["미발견"], c["확인필요"], c["오류"],
                             state.summary.get("필터제외", 0))
    except Exception as e:
        say("error", f"예상치 못한 오류: {e}")
        store.append_log(job_id, redact(traceback.format_exc()))
        store.finish(job_id, J.ERROR, error=redact(e))
        return J.ERROR

    # 결과 저장 (중단·정지여도 처리분은 저장)
    try:
        write_results(store.result_path(job_id), records=state.records,
                      unfound=state.unfound, ambiguous=state.ambiguous,
                      summary=state.summary, finance_years=1)
    except Exception as e:
        say("error", f"결과 저장 실패: {e}")
        store.finish(job_id, J.ERROR, error=redact(f"결과 저장 실패: {e}"))
        return J.ERROR

    s = state.summary
    # total = 입력 회사 수, processed = 지금까지 처리한 회사 수(체크포인트 누적)
    counts = {k: s.get(k, 0) for k in ("total", "success", "not_found", "ambiguous", "error")}
    counts["필터제외"] = s.get("필터제외", 0)
    counts["processed"] = len(state.processed_keys)

    if store.cancel_requested(job_id):
        status = J.CANCELED
    elif store.pause_requested(job_id):
        status = J.PAUSED
    elif s.get("stopped"):
        status = J.STOPPED          # 연결 장애 등으로 안전 정지 → 재큐잉 가능
    else:
        status = J.DONE
    if status == J.DONE:
        store.update_progress(job_id, s.get("total", 0), s.get("total", 0), "완료")
    else:
        # 멈춘 지점을 남긴다 (화면의 "1,630 / 16,000 · 처리분 저장됨")
        store.update_progress(job_id, counts["processed"], s.get("total", 0), "")
    say("info", f"작업 종료 - 상태 {status}, 요약 {counts}")
    store.finish(job_id, status, counts=counts,
                 stop_reason=stop_reason_text(last_error_msg) if status == J.STOPPED else "")
    return status


# ──────────────────────────── v2: 공공데이터로 추리고 볼타로 조회 ────────────────────────────
def build_sources():
    """환경변수의 인증키로 출처를 만든다. MOCK_MODE=1 이면 모의 출처."""
    from ..core.funnel import Sources
    if os.environ.get("MOCK_MODE") == "1":
        from ..sources import mock as M
        return Sources(nts=M.MockNts(), comwel=M.MockComwel(), nps=M.MockNps(), fsc=M.MockFsc(),
                       bolta=M.MockBolta())
    from ..sources.base import Http
    from ..sources.bolta import Bolta
    from ..sources.comwel import Comwel
    from ..sources.fsc import Fsc
    from ..sources.nps import Nps
    from ..sources.nts import NtsStatus
    common = os.environ.get("COMMON_KEY", "").strip()
    bolta_key = os.environ.get("BOLTA_API_KEY", "").strip()
    pub = Http(min_interval=_env_float("PUBLIC_API_INTERVAL", 0.1), secrets=(common,))
    return Sources(nts=NtsStatus(common, pub), comwel=Comwel(common, pub), nps=Nps(common, pub),
                   fsc=Fsc(common, pub),
                   bolta=Bolta(bolta_key, Http(min_interval=0.25, secrets=(bolta_key,))))


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


_STOP_REASON = {"quota": "외부 자료의 호출 한도에 닿아", "balance": "볼타 포인트 잔액이 부족해",
                "budget": "정해 둔 비용 한도에 닿아", "monthly": "이번 달 볼타 사용 한도에 닿아"}


def run_job_v2(store: J.JobStore, job: dict, sources=None) -> str:
    import json

    from ..core import funnel as F
    from ..excelio.writer_v2 import criteria_text, write_tm_results

    job_id = job["id"]
    opts = job.get("options") or {}
    criteria = F.Criteria.from_dict(opts.get("criteria"))
    tag = f"[{job_id}]"

    def say(level: str, msg: str) -> None:
        store.append_log(job_id, f"{now_seoul().strftime('%m-%d %H:%M:%S')}  [{level}] {redact(msg)}")

    try:
        companies = read_company_list(store.input_path(job_id))
    except Exception as e:
        say("error", f"입력 엑셀 읽기 실패: {e}")
        store.finish(job_id, J.ERROR, error=redact(f"입력 읽기 실패: {e}"))
        return J.ERROR
    if not companies:
        store.finish(job_id, J.ERROR, error="입력이 비어 있음")
        return J.ERROR
    store.set_input_total(job_id, len(companies))

    sp = store.state_path(job_id)
    try:
        with open(sp, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = F.new_state()

    def save() -> None:
        tmp = sp + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.replace(tmp, sp)

    src = sources or build_sources()
    cache_days = _env_float("CACHE_DAYS", 30)
    if cache_days > 0:
        from ..sources.cache import LookupCache, wrap_sources
        cache = LookupCache(os.path.join(os.path.dirname(store.root), "cache.db"), cache_days)
        src = wrap_sources(src, cache, bolta=os.environ.get("BOLTA_CACHE", "1") != "0")
    stop_check = lambda: store.stop_requested(job_id)       # noqa: E731
    last_save = [0.0]

    def pump(events, phase: str) -> None:
        for ev in events:
            if ev["type"] == "log":
                say(ev["level"], ev["message"])
                if ev["level"] != "info" or "끝" in ev["message"]:
                    log.info("%s %s", tag, redact(ev["message"]))
            elif time.time() - last_save[0] > 2:
                store.update_progress(job_id, ev["current"], ev["total"], ev["name"])
                last_save[0] = time.time()

    def write(phase_label: str) -> None:
        write_tm_results(store.result_path(job_id), state, criteria, {"phase_label": phase_label})

    def close(status: str, phase: str, label: str, **kw) -> str:
        counts = F.summary_counts(state)
        try:
            write(label)
        except Exception as e:
            say("error", f"결과 저장 실패: {e}")
            store.finish(job_id, J.ERROR, error=redact(f"결과 저장 실패: {e}"))
            return J.ERROR
        store.set_fields(job_id, phase=phase, cost_estimate=F.estimate_cost(state))
        say("info", f"작업 종료 - 상태 {status}, 통과 {counts['passed']}곳, 볼타 조회 {counts['bolta_done']}건, "
                    f"사용 {counts['cost']:,}원")
        store.finish(job_id, status, counts=counts, **kw)
        return status

    def interrupted(phase: str, label: str) -> str | None:
        if store.cancel_requested(job_id):
            return close(J.CANCELED, phase, label)
        if store.pause_requested(job_id):
            return close(J.PAUSED, phase, label)
        return None

    def stopped(e: "F.Stop", phase: str, label: str) -> str:
        say("error", f"멈춤: {e.reason}")
        if e.kind == "config":
            close(J.ERROR, phase, label)
            store.finish(job_id, J.ERROR, error="서버 계정 미설정: 인증키를 확인해 주세요")
            return J.ERROR
        # 한도 초과는 시간이 지나면 풀리므로 안전 정지(자동 재시작), 잔액·비용 한도는 사람이 풀어야 한다
        status = J.STOPPED if e.kind == "quota" else J.PAUSED
        return close(status, phase, label, stop_reason=_STOP_REASON.get(e.kind, ""))

    try:
        if not state.get("stage1_done"):
            store.set_fields(job_id, phase="stage1")
            say("info", f"작업 시작 - {len(companies)}건, 조건: {criteria_text(criteria)}, "
                        f"소유자 {job.get('owner_email', '')}")
            try:
                pump(F.run_stage1(companies, criteria, src, state, stop_check, save), "stage1")
            except F.Stop as e:
                return stopped(e, "stage1", "1단계 진행 중 멈춤")
            if not state.get("stage1_done"):
                return interrupted("stage1", "1단계 진행 중 멈춤") or close(J.PAUSED, "stage1", "1단계 진행 중 멈춤")

        job = store.get(job_id) or job
        estimate = F.estimate_cost(state)
        mode = opts.get("bolta_mode", "confirm")
        if estimate == 0 or mode == "none" or job.get("skip_bolta"):
            c = F.summary_counts(state)
            store.update_progress(job_id, c["total"], c["total"], "완료")
            return close(J.DONE, "done", "완료" if state["stage2"] else "1단계까지 완료 (볼타 조회 없음)")
        auto_ok = mode == "auto" and estimate <= int(opts.get("auto_limit") or 0)
        if not (job.get("approved") or auto_ok):
            say("info", f"비용 확인 대기 - 통과 {len(F.passed_brns(state))}곳, 볼타 조회 예상 최대 {estimate:,}원")
            return close(J.AWAITING, "awaiting", "1단계 완료, 볼타 조회 전")

        store.set_fields(job_id, phase="stage2")
        say("info", f"2단계 시작 - 볼타 조회 {estimate // 90}건, 예상 최대 {estimate:,}원")
        limit = opts.get("max_cost") or _env_int("BOLTA_JOB_LIMIT", 0) or None
        monthly = _env_int("BOLTA_MONTHLY_LIMIT", 0)
        if monthly:
            room = state["cost"] + max(0, monthly - store.month_spend())   # 이번 달에 더 쓸 수 있는 데까지
            limit = room if limit is None else min(limit, room)
        before = state["cost"]
        try:
            pump(F.run_stage2(src, state, stop_check, save, max_cost=limit), "stage2")
        except F.Stop as e:
            if e.kind == "budget" and monthly and limit == room:
                e.reason = f"이번 달 볼타 한도 {monthly:,}원에 닿았습니다"
                e.kind = "monthly"
            return stopped(e, "stage2", "2단계 진행 중 멈춤")
        finally:
            store.add_spend(state["cost"] - before)
        if F.estimate_cost(state) > 0:
            return interrupted("stage2", "2단계 진행 중 멈춤") or close(J.PAUSED, "stage2", "2단계 진행 중 멈춤")
        c = F.summary_counts(state)
        store.update_progress(job_id, c["total"], c["total"], "완료")
        return close(J.DONE, "done", "완료")
    except Exception as e:
        say("error", f"예상치 못한 오류: {e}")
        store.append_log(job_id, redact(traceback.format_exc()))
        try:
            save()
        except Exception:
            pass
        store.finish(job_id, J.ERROR, error=redact(e))
        return J.ERROR


def _match_fields(options: dict):
    """작업 옵션 → 대조 기준. 예전(대조 기준 옵션이 없던 때) 작업은 사업자번호를
    항상 자동으로 썼으므로, 그 동작을 그대로 유지한다."""
    nf = options.get("narrow_fields")
    if nf is not None and int(options.get("match_version") or 1) < 2:
        nf = list(nf) + ["사업자번호"]
    return nf


def stop_reason_text(msg: str) -> str:
    """안전 정지 로그를 화면용 이유 문구로 바꾼다. 예: '사이트 연결 오류가 5번 이어져'"""
    import re
    m = re.search(r"연속 (\d+)건 오류", msg or "")
    if m:
        return f"사이트 연결 오류가 {m.group(1)}번 이어져"
    if "재로그인" in (msg or ""):
        return "다시 로그인이 계속 실패해"
    return ""


def _live_counts(state: PipelineState) -> dict:
    """진행 중 상태 집계 (stdout 진행 로그용)."""
    c = {"성공": 0, "미발견": 0, "확인필요": 0, "오류": 0}
    for r in state.records:
        s = r.get("조회상태")
        if s in c:
            c[s] += 1
    return c


def cleanup(store: J.JobStore) -> None:
    removed = store.cleanup(_env_int("RETENTION_DAYS", 30))
    if removed:
        log.info("보관 기간 경과 작업 삭제: %d건", len(removed))
    # debug/ 스크린샷 정리 (collector 가 cwd/debug 에 저장)
    dbg = Path("debug")
    if dbg.is_dir():
        cutoff = time.time() - _env_int("DEBUG_RETENTION_DAYS", 7) * 86400
        for p in dbg.glob("*.png"):
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink()
            except OSError:
                pass


def main() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    data_dir = os.environ.get("DATA_DIR", "/data")
    os.makedirs(data_dir, exist_ok=True)
    os.chdir(data_dir)                 # debug/ 스크린샷도 볼륨 안에 저장
    store = J.JobStore(data_dir)
    cfg = _load_cfg()
    poll = _env_int("POLL_SEC", 5)

    reset = store.reset_stale_running()
    if reset:
        log.info("재시작: 중단된 작업 %d건을 재개 대기열로 복귀", len(reset))
    log.info("nice-worker 시작 (data=%s, mock=%s)", data_dir, os.environ.get("MOCK_MODE") == "1")

    last_cleanup = 0.0
    while True:
        for jid in store.auto_requeue_stopped():
            log.info("안전 정지된 작업 자동 재시작: %s", jid)
        job = store.claim_next()
        if job is None:
            if time.time() - last_cleanup > 86400:
                cleanup(store)
                last_cleanup = time.time()
            time.sleep(poll)
            continue
        log.info("작업 시작 %s (%s)", job["id"], job.get("name"))
        try:
            status = run_job(store, job, cfg)
        except Exception as e:         # run_job 내부에서 못 잡은 경우의 최후 방어
            # 스택트레이스는 계정 값이 섞일 수 있어 stdout 에 그대로 찍지 않는다
            log.error("작업 실패 %s: %s", job["id"], redact(e))
            store.finish(job["id"], J.ERROR, error=redact(e))
            status = J.ERROR
        log.info("작업 종료 %s → %s", job["id"], status)


if __name__ == "__main__":
    sys.exit(main())
