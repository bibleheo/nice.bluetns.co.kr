"""디자인 시스템 검사: 두 모드 모두 대비 4.5:1 이상, 설정 파일과 토큰 일치, 다크 모드 바탕이 순수 검정이 아님."""
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from nice_bizline.app.web import theme as T  # noqa: E402

CONFIG = Path(__file__).resolve().parents[2] / ".streamlit" / "config.toml"


def test_all_text_pairs_meet_wcag_aa():
    bad = [(m, a, b, round(T.contrast(T.TOKENS[m][a], T.TOKENS[m][b]), 2))
           for m in T.TOKENS for a, b in T.TEXT_PAIRS
           if T.contrast(T.TOKENS[m][a], T.TOKENS[m][b]) < 4.5]
    assert bad == []


def test_streamlit_theme_matches_tokens():
    cfg = tomllib.loads(CONFIG.read_text("utf-8"))["theme"]
    assert "base" not in cfg                       # 라이트·다크 두 가지 → 기기 설정 자동 반영
    for mode in ("light", "dark"):
        t, c = T.TOKENS[mode], cfg[mode]
        assert c["primaryColor"] == t["primary"] and c["backgroundColor"] == t["bg"]
        assert c["textColor"] == t["text"] and c["secondaryBackgroundColor"] == t["surface-2"]
        assert c["linkColor"] == t["link"] and c["borderColor"] == t["border"]
    assert cfg["baseFontSize"] >= 16


def test_dark_is_not_pure_black():
    assert T.TOKENS["dark"]["bg"].upper() != "#000000"
    assert T._luminance(T.TOKENS["dark"]["bg"]) > 0.005


def test_breakpoints_and_touch_targets_in_css():
    css = T.page_css()
    for bp in ("max-width:767px", "min-width:1280px", "min-width:1920px", "min-width:2560px", "max-width:359px"):
        assert bp in css
    assert "--n-touch:44px" in css and "min-height:var(--n-touch)" in css
    assert "prefers-color-scheme: dark" in css


def test_mode_switch_has_three_choices():
    html = T.mode_switch_html()
    assert all(f'data-mode="{m}"' in html for m in ("System", "Light", "Dark"))
    assert "stActiveTheme-" in T.THEME_SCRIPT


def test_script_survives_html_sanitizer():
    import re
    body = T.THEME_SCRIPT[len("<script>"):-len("</script>")]
    assert not re.search(r"<[/\w!?]", body)     # DOMPurify 가 지우는 모양이 없어야 실행된다
