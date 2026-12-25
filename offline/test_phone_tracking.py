"""Offline coverage for the two independent comparisons in landing-ui."""
import json
from types import SimpleNamespace

import pytest

from landing_checks.runtime import Incomplete
from ui_checks import links
from ui_checks.config import WP, phones
from ui_checks.reference import parse
from validation.config import PHONE, INVALID_PHONE


def line(value, block="header", target=None, attrs="class=PHONE"):
    return f'<{block}><a {attrs} href="tel:{target or value}">{value}</a></{block}>'


def source(*labels):
    rows = [["", label, "Верстка", PHONE] for label in labels]
    rules = parse(rows, {"beeline-ru.online"})
    return {"read_at": "fixture", "rules": [vars(rule) for rule in rules]}


@pytest.fixture
def observe(browser, monkeypatch):
    page = browser.new_page(service_workers="block")
    page.context.route("**/*", lambda route: route.abort())
    monkeypatch.setattr(links, "TRACKING_WAIT_MS", 200)
    case = next(c for c in phones("beeline") if c.url == WP)
    data = {}

    def run(html, dom, directory=None, error=None):
        page.set_content(dom)
        response = SimpleNamespace(text=lambda: html)
        args = page, response, case, None, data, directory or source("beeline-ru.online")
        if error:
            with pytest.raises(error):
                links.check_links(*args)
        else:
            links.check_links(*args)
        assert PHONE not in json.dumps(data) and INVALID_PHONE not in json.dumps(data)
        return data

    yield run
    page.context.close()


def test_delayed_replacement_and_independent_footer(observe):
    html = line(PHONE) + line(PHONE, "footer")
    dom = html + f"""<script>setTimeout(()=>{{
        document.querySelector('header').outerHTML = '{line(INVALID_PHONE)}'
    }}, 80)</script>"""
    result = observe(html, dom)
    header, footer = result["observed"]
    assert header["change"] == "changed"
    assert result["tracking_status"] == "changed"
    assert links.tracking_outcome(dict(result, uis_script_failed=True)) == "changed"
    assert header["expected_html"] == "…" + PHONE[-4:]
    assert header["tracking_number"] == "…" + INVALID_PHONE[-4:]
    assert footer["change"] == "unchanged" and footer["tracking_number"] is None
    assert result["layout_rows"] == [1]


def test_wrong_layout_cannot_be_repaired_by_tracking(observe):
    result = observe(line(INVALID_PHONE), line(PHONE), error=AssertionError)
    assert not result["layout"][0]["text_matches"]
    assert result["tracking_status"] == "incomplete"
    assert result["observed"][0]["change"] == "changed"


def test_text_only_change_is_a_defect(observe):
    result = observe(line(PHONE), line(INVALID_PHONE, target=PHONE), error=AssertionError)
    row, = result["observed"]
    assert result["tracking_status"] == "ui_error"
    assert row["change"] == "invalid" and row["tracking_number"] is None


def test_unmapped_variant_keeps_evidence(observe):
    result = observe(line(PHONE), line(INVALID_PHONE), source("beeline-ru.online - А"), Incomplete)
    assert result["layout_rows"] == [1] and "directory_number" not in result
    assert result["observed"][0]["tracking_number"] == "…" + INVALID_PHONE[-4:]


def test_conflicting_layout_has_no_baseline(observe):
    result = observe(line(PHONE) + line(INVALID_PHONE), line(PHONE), source(), Incomplete)
    assert result["observed"][0]["change"] == "unknown"
    assert result["observed"][0]["tracking_number"] is None


@pytest.mark.parametrize("attrs", [
    "class=PHONE", "data-testid=mts-header-phone", "class=header__contact data-ct-phone",
])
def test_formatting_and_duplicated_source_are_not_tracking(observe, attrs):
    html = line(PHONE, attrs=attrs)
    result = observe(html + html, line("+7 " + PHONE, target="8" + PHONE, attrs=attrs))
    assert result["observed"][0]["change"] == "unchanged"


def test_no_replacement_with_failed_script_keeps_layout_evidence(observe):
    result = observe(line(PHONE), line(PHONE))
    assert result["layout_status"] == "matched" and result["tracking_status"] == "unchanged"
    assert links.tracking_outcome(dict(result, uis_script_failed=True)) == "script_unavailable"
    assert links.tracking_outcome(dict(result, load_complete=False)) == "incomplete"


def test_same_suffix_is_compared_before_masking():
    other = INVALID_PHONE[:-4] + PHONE[-4:]
    row = links.observation({"text": other, "href": "tel:" + other, "block": "header"},
                            {"header": PHONE})
    assert row["change"] == "changed" and row["tracking_number"] == row["expected_html"]


@pytest.mark.parametrize("permanent", [True, False])
def test_footer_under_overlay(observe, permanent):
    html = line(PHONE) + line(PHONE, "footer")
    # The footer starts behind a fixed bar. A full-screen overlay cannot be scrolled away.
    height = "100vh" if permanent else "20vh"
    dom = html + f"""<style>
        body {{margin:0; min-height:200vh}}
        header {{position:relative; z-index:2}}
        footer {{position:absolute; top:90vh}}
        aside {{position:fixed; z-index:1; bottom:0; left:0; width:100%; height:{height}}}
    </style><aside></aside>"""
    result = observe(html, dom, error=AssertionError if permanent else None)
    header, footer = result["observed"]
    assert header["ui_ok"] and footer["consistent"]
    assert footer["clickable"] is not permanent
    if permanent:
        assert result["tracking_status"] == "ui_error" and footer["click_error"] in result["reason"]


@pytest.mark.parametrize("cover", [0, 1, 2])
def test_wrapped_footer_requires_both_fragments(observe, cover):
    # The centre of the bounding box is unrelated footer text between the lines.
    html = line(PHONE) + line(PHONE, "footer")
    dom = line(PHONE) + f"""<style>
        footer {{width:32ch; font:16px/24px monospace}}
    </style><footer>{'x'*26} <a class=PHONE href="tel:{PHONE}">{PHONE[:3]} {PHONE[3:]}</a></footer>
    <script>
      const el = document.querySelector('footer a');
      const rect = el.getClientRects()[{cover}-1];
      if (rect) {{
        const layer = document.createElement('aside');
        Object.assign(layer.style, {{position:'fixed', top:rect.top+'px', left:rect.left+'px',
            width:rect.width+'px', height:rect.height+'px', zIndex:50}});
        document.body.append(layer);
      }}
    </script>"""
    result = observe(html, dom, error=AssertionError if cover else None)
    footer = result["observed"][-1]
    assert footer["fragments"] == 2 and footer["consistent"]
    assert footer["ui_ok"] == (not cover)
    assert [x["fragment"] for x in footer["blocked_fragments"]] == ([cover] if cover else [])
    if cover:
        assert footer["remaining_obstruction"] == "плавающая панель"
        assert result["tracking_status"] == "ui_error"


@pytest.mark.parametrize("mode", ["dismissible", "stuck", "unrelated"])
def test_second_footer_tilda_banner(observe, mode):
    html = line(PHONE) + line(PHONE, "footer") + line(PHONE, "footer")
    caption = "Мы используем cookies" if mode != "unrelated" else "Подключить тариф"
    action = "this.parentElement.remove()" if mode != "stuck" else "void 0"
    dom = html + f"""<style>
        footer + footer {{position:fixed; bottom:24px}}
        .t886 {{position:fixed; bottom:0; z-index:5; width:100%; height:100px}}
    </style><div class="t886">{caption}
      <div class="t886__btn" onclick="{action}">OK</div></div>"""
    result = observe(html, dom, error=None if mode == "dismissible" else AssertionError)
    header, first, second = result["observed"]
    assert header["ui_ok"] and first["ui_ok"]
    assert second["obstruction"] == "панель Tilda"
    if mode == "dismissible":
        assert second["cookie_dismissed"] and second["ui_ok"]
    else:
        assert second["remaining_obstruction"] == "панель Tilda"
        assert not second["ui_ok"] and result["tracking_status"] == "ui_error"
