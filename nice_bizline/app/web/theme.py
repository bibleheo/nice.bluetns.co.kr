"""디자인 시스템: 색 토큰(라이트·다크), 간격·글자 규칙, 반응형 레이아웃.

원칙
- 색은 모두 CSS 변수(--n-*)로만 쓴다. 화면 코드에 색 값을 직접 쓰지 않는다.
- 라이트·다크 두 모드 모두 본문 글자 대비 4.5:1 이상 (tests/test_theme.py 가 검사한다).
- 다크 모드는 순수 검정 대신 짙은 회색.
- 본문 16px, 행간 1.5 이상. 보조 문구도 14px 아래로 내리지 않는다.
- 기준 화면 1920px, 확장 2560px. 초광폭에서는 콘텐츠 폭을 제한하고, 2560px 에서는 목록을 두 열로 늘린다.
- 브레이크포인트 360 / 768 / 1280 / 1920 / 2560. 768px 아래는 터치 영역 44px 이상.

Streamlit 기본 위젯 색은 .streamlit/config.toml 의 [theme.light]/[theme.dark] 가 맡고,
이 파일은 직접 그리는 HTML(머리말, 요약 카드, 단계 제목 등)과 레이아웃 보정을 맡는다.
두 곳의 값이 같아야 하므로 config.toml 을 바꾸면 TOKENS 도 함께 바꾼다.
"""
from __future__ import annotations

# 라이트·다크 색 토큰. config.toml 의 [theme.light]/[theme.dark] 와 같은 값.
TOKENS: dict[str, dict[str, str]] = {
    "light": {
        "bg": "#F5F6F8",            # 페이지 바탕
        "surface": "#FFFFFF",       # 카드
        "surface-2": "#EEF1F5",     # 입력칸, 옅은 강조 바탕
        "border": "#D9DEE5",
        "text": "#191C21",
        "text-muted": "#555C69",    # 보조 글자
        "primary": "#2456A6",       # 주 버튼, 강조
        "primary-text": "#FFFFFF",  # 주 버튼 위 글자
        "primary-soft": "#E6EEFA",  # 선택·강조 바탕
        "link": "#1F4E9A",
        "success": "#1B7A43",
        "warning": "#8A5300",
        "warning-soft": "#FFF4DD",
        "danger": "#B42318",
        "focus": "#2456A6",
        "portal-border": "#E2E5EA",  # 포털 공통 '포털로 이동' 버튼 규격 값
    },
    "dark": {
        "bg": "#15171B",
        "surface": "#1E2126",
        "surface-2": "#272B31",
        "border": "#363B44",
        "text": "#E8EAED",
        "text-muted": "#A9B0BB",
        "primary": "#3B6FC2",
        "primary-text": "#FFFFFF",
        "primary-soft": "#1E2C44",
        "link": "#8DB5F5",
        "success": "#5CC98B",
        "warning": "#F2B65A",
        "warning-soft": "#3A2E17",
        "danger": "#F28B82",
        "focus": "#8DB5F5",
        "portal-border": "#363B44",
    },
}

# 글자에 쓰는 색과 그 바탕. 대비 검사 대상.
TEXT_PAIRS = [
    ("text", "bg"), ("text", "surface"), ("text", "surface-2"),
    ("text-muted", "bg"), ("text-muted", "surface"), ("text-muted", "surface-2"),
    ("primary-text", "primary"), ("link", "surface"), ("link", "bg"),
    ("success", "surface"), ("warning", "surface"), ("warning", "warning-soft"),
    ("danger", "surface"), ("text", "primary-soft"),
]


def _luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    rgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _vars(mode: str) -> str:
    return ";".join(f"--n-{k}:{v}" for k, v in TOKENS[mode].items())


def page_css() -> str:
    light, dark = _vars("light"), _vars("dark")
    return f"""<style>
/* ── 토큰: data-nice-theme 는 theme_script() 가 실제 화면 바탕색을 보고 정한다.
      스크립트가 돌기 전에는 시스템 설정을 따른다. ── */
:root{{{light}}}
@media (prefers-color-scheme: dark){{:root:not([data-nice-theme="light"]){{{dark}}}}}
:root[data-nice-theme="light"]{{{light}}}
:root[data-nice-theme="dark"]{{{dark}}}

/* ── 간격·글자 규칙 ── */
:root{{--n-space-1:4px;--n-space-2:8px;--n-space-3:12px;--n-space-4:16px;--n-space-5:24px;
  --n-space-6:32px;--n-radius:10px;--n-radius-sm:8px;--n-touch:44px}}
.stApp{{line-height:1.6}}
.stApp p,.stApp li{{line-height:1.6}}
[data-testid="stCaptionContainer"],[data-testid="stCaptionContainer"] p{{font-size:14px;line-height:1.55}}

/* ── 레이아웃: 기준 1920, 확장 2560, 초광폭 폭 제한 ── */
header[data-testid="stHeader"]{{background:transparent;height:0}}
.stMainBlockContainer,.block-container{{max-width:1480px;padding:24px 40px 64px}}
@media (min-width:1920px){{.stMainBlockContainer,.block-container{{max-width:1600px}}}}
@media (min-width:2560px){{.stMainBlockContainer,.block-container{{max-width:2240px;padding:32px 56px 72px}}}}
@media (max-width:1279px){{.stMainBlockContainer,.block-container{{padding:20px 24px 56px}}}}
@media (max-width:767px){{.stMainBlockContainer,.block-container{{padding:12px 16px 48px}}}}

/* 카드: 테두리 있는 컨테이너는 한 단계 밝은 면으로 */
[data-testid="stVerticalBlockBorderWrapper"],.stVerticalBlock[data-testid="stVerticalBlock"][style*="border"]{{
  background:var(--n-surface);border-radius:var(--n-radius)}}
[data-testid="stExpander"] details{{background:var(--n-surface);border-radius:var(--n-radius)}}

/* 2560px 에서 목록을 두 열로 (정보 밀도 확장) */
@media (min-width:2200px){{
  .st-key-grid_done,.st-key-grid_attention{{display:grid!important;grid-template-columns:1fr 1fr;gap:16px;align-items:start}}
}}

/* 등록 화면 오른쪽 요약은 화면에 붙어 따라온다 (1280px 이상) */
@media (min-width:1280px){{.st-key-reg_aside{{position:sticky;top:16px}}}}

/* 선택된 탭·구간 버튼 글자: 주 색 대신 글자용 강조색 (다크 모드에서 주 색은 대비가 모자람) */
[data-testid="stTab"][aria-selected="true"],[data-testid="stTab"][aria-selected="true"] p,
[data-baseweb="tab"][aria-selected="true"] p{{color:var(--n-link)!important}}
button[data-variant="segmented_control"][aria-checked="true"],button[data-variant="segmented_control"][aria-checked="true"] p{{color:var(--n-link)!important}}
[data-testid="stFileUploaderFileData"] small,[data-testid="stFileUploaderFile"] small{{font-size:14px}}

/* ── 터치: 768px 아래 44px ── */
@media (max-width:767px){{
  .stButton button,.stDownloadButton button,[data-testid="stBaseButton-secondary"],
  [data-testid="stBaseButton-primary"],[data-testid="stPopover"] button{{min-height:var(--n-touch)}}
  [data-testid="stTab"],[data-baseweb="tab"]{{min-height:var(--n-touch)}}
  .stRadio label,.stCheckbox label{{min-height:var(--n-touch);align-items:center}}
  button[data-variant="segmented_control"]{{min-height:var(--n-touch)}}
  [data-testid="stNumberInputStepDown"],[data-testid="stNumberInputStepUp"]{{min-width:var(--n-touch);min-height:var(--n-touch)}}
  [data-testid="stNumberInput"] input,[data-testid="stTextInput"] input{{min-height:var(--n-touch)}}
  [data-testid="stFileChipDeleteBtn"] button,[data-testid="stFileUploaderDropzone"] button{{min-width:var(--n-touch);min-height:var(--n-touch)}}
  .n-user .n-link{{display:inline-flex;align-items:center;min-height:var(--n-touch);padding:0 4px}}
}}

/* ── 머리말 ── */
.n-top{{display:flex;align-items:center;gap:16px;flex-wrap:wrap;margin:4px 0 4px}}
.n-brand{{display:flex;align-items:center;gap:16px;min-width:0;flex:1 1 auto}}
.n-title{{margin:0;padding:0;font-size:28px;font-weight:700;line-height:1.25;color:var(--n-text);white-space:nowrap}}
.n-sub{{margin:2px 0 0;font-size:15px;line-height:1.5;color:var(--n-text-muted)}}
.n-portal{{display:inline-flex;align-items:center;gap:8px;box-sizing:border-box;height:36px;padding:0 12px 0 7px;
  border:1px solid var(--n-portal-border);border-radius:10px;background:var(--n-surface);color:var(--n-text);
  font-size:14px;font-weight:600;line-height:1;text-decoration:none;white-space:nowrap;flex:none}}
.n-portal:hover{{background:var(--n-surface-2);color:var(--n-text);text-decoration:none}}
.n-portal img{{width:22px;height:22px;flex:none;display:block}}
.n-user{{display:flex;align-items:center;gap:12px;flex:none;font-size:14px;color:var(--n-text-muted)}}
.n-user b{{color:var(--n-text);font-weight:600}}
.n-link,.n-link:visited{{color:var(--n-link);text-decoration:underline;text-underline-offset:2px}}
.n-mode{{display:inline-flex;border:1px solid var(--n-border);border-radius:var(--n-radius);overflow:hidden;background:var(--n-surface)}}
.n-mode button{{all:unset;cursor:pointer;display:inline-flex;align-items:center;gap:4px;height:34px;padding:0 10px;
  font-size:14px;color:var(--n-text-muted)}}
.n-mode button[aria-pressed="true"]{{background:var(--n-primary-soft);color:var(--n-text);font-weight:600}}
.n-mode button:focus-visible,.n-portal:focus-visible,.n-link:focus-visible{{outline:2px solid var(--n-focus);outline-offset:2px}}
@media (max-width:767px){{
  .n-title{{font-size:22px}} .n-portal{{height:44px}} .n-mode button{{height:44px;padding:0 12px}}
  .n-user .n-email{{display:none}} .n-sub{{font-size:14px}}
}}
@media (max-width:400px){{.n-portal .n-portal-text{{display:none}} .n-portal{{padding:0 10px}}}}

/* ── 요약 카드 줄 ── */
.n-kpis{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin:16px 0 4px}}
.n-kpi{{background:var(--n-surface);border:1px solid var(--n-border);border-radius:var(--n-radius);padding:14px 16px}}
.n-kpi .k{{font-size:14px;color:var(--n-text-muted);line-height:1.4}}
.n-kpi .v{{font-size:24px;font-weight:700;color:var(--n-text);line-height:1.3;margin-top:2px;font-variant-numeric:tabular-nums}}
.n-kpi .v small{{font-size:14px;font-weight:600;color:var(--n-text-muted);margin-left:4px}}
.n-kpi.attn{{border-color:var(--n-warning);background:var(--n-warning-soft)}}
.n-kpi.attn .v{{color:var(--n-warning)}}
@media (max-width:1279px){{.n-kpis{{grid-template-columns:repeat(2,minmax(0,1fr))}}}}
@media (max-width:359px){{.n-kpis{{grid-template-columns:1fr}}}}

/* ── 단계 제목 ── */
.n-step{{display:flex;align-items:flex-start;gap:12px;margin:20px 0 8px}}
.n-step .num{{flex:none;width:28px;height:28px;border-radius:50%;background:var(--n-primary);color:var(--n-primary-text);
  font-size:14px;font-weight:700;display:flex;align-items:center;justify-content:center;margin-top:1px}}
.n-step h3{{margin:0;padding:0;font-size:19px;font-weight:700;line-height:1.4;color:var(--n-text)}}
.n-step p{{margin:2px 0 0;font-size:15px;line-height:1.5;color:var(--n-text-muted)}}
.n-tag{{display:inline-block;margin-left:8px;padding:1px 8px;border-radius:999px;font-size:14px;font-weight:600;
  vertical-align:2px;background:var(--n-surface-2);color:var(--n-text-muted)}}
.n-tag.paid{{background:var(--n-warning-soft);color:var(--n-warning)}}
.n-group{{display:flex;align-items:baseline;gap:8px;margin:20px 0 8px;font-size:17px;font-weight:700;color:var(--n-text)}}
.n-group span{{font-size:14px;font-weight:500;color:var(--n-text-muted)}}
.n-hr{{border:none;border-top:1px solid var(--n-border);margin:4px 0}}
.n-foot{{margin-top:32px;font-size:14px;color:var(--n-text-muted)}}

/* ── 표: 넓은 화면은 표, 768px 아래는 카드 ── */
.n-table{{width:100%;border-collapse:collapse;font-size:15px;line-height:1.5}}
.n-table th{{text-align:left;font-weight:600;color:var(--n-text-muted);background:var(--n-surface-2);
  padding:8px 12px;border-bottom:1px solid var(--n-border);font-size:14px}}
.n-table td{{padding:9px 12px;border-bottom:1px solid var(--n-border);color:var(--n-text);font-variant-numeric:tabular-nums}}
@media (max-width:767px){{
  .n-table thead{{display:none}}
  .n-table,.n-table tbody,.n-table tr,.n-table td{{display:block;width:100%;box-sizing:border-box}}
  .n-table tr{{border:1px solid var(--n-border);border-radius:var(--n-radius-sm);margin-bottom:8px;padding:6px 0;background:var(--n-surface)}}
  .n-table td{{border:none;padding:4px 12px;display:flex;gap:12px}}
  .n-table td::before{{content:attr(data-label);flex:none;width:84px;color:var(--n-text-muted);font-size:14px}}
}}

/* ── 상태 화면 ── */
.n-state{{text-align:center;padding:40px 16px;color:var(--n-text-muted)}}
.n-state .t{{font-size:18px;font-weight:700;color:var(--n-text);margin-bottom:4px}}
.n-flow{{display:inline-block;text-align:left;margin:12px auto 0;padding-left:22px;color:var(--n-text);line-height:1.8}}

@media (prefers-reduced-motion: reduce){{*{{transition:none!important;animation:none!important}}}}
</style>"""


# 실제 화면 바탕색을 보고 data-nice-theme 을 정한다 (Streamlit 설정 메뉴나 아래 전환 버튼으로 바뀌어도 따라감).
# 전환 버튼은 Streamlit 이 쓰는 저장 키(stActiveTheme-<경로>-v2)에 값을 넣고 다시 불러온다.
# 주의: st.html 의 정리기(DOMPurify)는 "<" 뒤에 글자·숫자가 오는 스크립트를 통째로 지운다.
#       스크립트 안에서 "<" 비교를 쓰지 말 것 (test_theme.py 가 검사).
THEME_SCRIPT = """<script>
(function(){
  var root=document.documentElement;
  var KEY='stActiveTheme-'+window.location.pathname+'-v2';
  function lum(c){var m=(c||'').match(/\\d+(\\.\\d+)?/g);if(!m)return 1;
    return (0.2126*m[0]+0.7152*m[1]+0.0722*m[2])/255;}
  function sync(){var app=document.querySelector('.stApp');if(!app)return;
    var mode=0.5>lum(getComputedStyle(app).backgroundColor)?'dark':'light';
    if(root.dataset.niceTheme!==mode)root.dataset.niceTheme=mode;
    var saved='System';try{saved=JSON.parse(localStorage.getItem(KEY)||'"System"')}catch(e){}
    document.querySelectorAll('.n-mode button').forEach(function(b){
      b.setAttribute('aria-pressed',String(b.dataset.mode===saved));});}
  if(!window.__niceTheme){window.__niceTheme=true;
    document.addEventListener('click',function(e){var b=e.target.closest&&e.target.closest('.n-mode button');
      if(!b)return;try{localStorage.setItem(KEY,JSON.stringify(b.dataset.mode))}catch(err){}
      window.location.reload();});
    setInterval(sync,800);
    if(window.matchMedia)window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change',sync);}
  sync();
})();
</script>"""


def table_html(columns: list[str], rows: list[dict]) -> str:
    """작은 표. 768px 아래에서는 행마다 카드로 바뀐다 (열 이름이 각 칸 앞에 붙는다)."""
    import html as h
    head = "".join(f"<th>{h.escape(c)}</th>" for c in columns)
    body = "".join("<tr>" + "".join(f'<td data-label="{h.escape(c)}">{h.escape(str(r.get(c, "")))}</td>'
                                    for c in columns) + "</tr>" for r in rows)
    return f'<table class="n-table"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'


def mode_switch_html() -> str:
    """화면 모드 전환: 시스템 / 라이트 / 다크."""
    btn = ('<button type="button" data-mode="{m}" aria-pressed="false" title="{t}">{l}</button>')
    return ('<div class="n-mode" role="group" aria-label="화면 모드">'
            + btn.format(m="System", t="기기 설정을 따릅니다", l="자동")
            + btn.format(m="Light", t="밝은 화면", l="라이트")
            + btn.format(m="Dark", t="어두운 화면", l="다크")
            + "</div>")
