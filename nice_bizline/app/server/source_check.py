"""출처 점검: 인증키가 맞는지, 응답이 예상한 모양인지 한 번에 확인한다.

  docker compose exec nice-worker python -m nice_bizline.app.server.source_check [사업자번호] [회사명]

- 사업자번호를 안 주면 볼타 시험 번호(1000000014)를 쓴다. 공공데이터는 실제 번호를 줘야 값이 나온다.
- 볼타는 시험 키(test_)일 때만 호출한다. 운영 키로는 --bolta 를 붙여야 호출한다 (1건 90원).
- 인증키 값은 출력하지 않는다. 출력은 그대로 전달해도 된다.
"""
from __future__ import annotations

import os
import sys

from ..core.redact import redact
from ..sources.base import NotConfigured, QuotaExceeded, SourceError, digits, valid_brn
from .worker import build_sources


def _line(name: str, ok: bool | None, text: str) -> None:
    mark = {True: "정상", False: "실패", None: "건너뜀"}[ok]
    print(f"[{mark}] {name}: {redact(text)}")


def _try(name: str, fn) -> bool | None:
    try:
        got = fn()
    except NotConfigured as e:
        _line(name, False, f"인증키 없음 또는 거부 ({e})")
        return False
    except QuotaExceeded as e:
        _line(name, False, f"호출 한도 ({e})")
        return False
    except SourceError as e:
        _line(name, False, str(e))
        return False
    except Exception as e:                       # 응답 모양이 예상과 다를 때
        _line(name, False, f"응답 해석 실패: {type(e).__name__}: {e}")
        return False
    if got is None:
        _line(name, True, "호출 성공, 이 번호의 자료는 없음")
    else:
        filled = {k: v for k, v in got.items() if v not in ("", None)} if isinstance(got, dict) else got
        _line(name, True, f"{filled}")
    return True


def main(argv: list[str] | None = None) -> int:
    args = [a for a in (argv if argv is not None else sys.argv[1:]) if not a.startswith("--")]
    flags = [a for a in (argv if argv is not None else sys.argv[1:]) if a.startswith("--")]
    brn = digits(args[0]) if args else "1000000014"
    name = args[1] if len(args) > 1 else ""
    print(f"사업자번호 {brn} ({'검증 통과' if valid_brn(brn) else '검증 숫자 안 맞음'})"
          + (f", 회사명 {name}" if name else ""))
    for key in ("COMMON_KEY", "BOLTA_API_KEY"):
        v = os.environ.get(key, "")
        print(f"  {key}: {'있음 (' + str(len(v)) + '자)' if v else '없음'}")
    src = build_sources()
    results = [
        _try("국세청 상태조회", lambda: src.nts.check([brn]).get(brn)),
        _try("근로복지공단 고용보험", lambda: src.comwel.lookup(brn)),
    ]
    if name:
        results.append(_try("국민연금 가입 사업장", lambda: src.nps.lookup(brn, name)))
        crno = {}
        results.append(_try("금융위 기업 기본정보", lambda: crno.setdefault("v", src.fsc.find_crno(brn, name))
                            and {"법인등록번호": crno["v"]}))
        if crno.get("v"):
            results.append(_try("금융위 재무정보", lambda: src.fsc.revenue(crno["v"])))
    else:
        _line("국민연금·금융위", None, "회사명을 함께 줘야 조회합니다")
    if getattr(src.bolta, "test_mode", False) or "--bolta" in flags:
        results.append(_try("볼타 상세 조회", lambda: src.bolta.detail(brn)))
    else:
        _line("볼타 상세 조회", None, "운영 키입니다. 호출하려면 --bolta (1건 90원)")
    return 0 if all(r is not False for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
