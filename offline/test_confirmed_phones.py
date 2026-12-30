"""Rules approved for direct visits to the eleven Beeline and RTK pages."""
import json
from types import SimpleNamespace

import pytest

from landing_checks.runtime import Incomplete
from ui_checks import links
from ui_checks.config import BEELINE_AB, RTK_LAYOUT, WP, phones
from ui_checks.reference import layout_numbers, parse
from validation.config import PHONE, INVALID_PHONE

ONLINE = "https://online-beeline.ru/"
RTK = "https://rtk-home.ru/"
CASES = {c.url: c for c in phones() if c.action == "number"}


def source(domain, extra=""):
    labels = [f"Динамика // Разные источники // {domain}{extra} - {v}" for v in ("А", "Б")]
    if domain == "online-beeline.ru":
        labels = [domain + " контекст", domain + " контекст - Б"]
    rows = [["", label, "Верстка", n] for label, n in zip(labels, (PHONE, INVALID_PHONE))]
    return {"read_at": "fixture", "rules": [vars(r) for r in parse(rows, {domain})]}


@pytest.mark.parametrize("url", sorted(BEELINE_AB))
def test_both_variants_are_allowed_before_page_is_read(url):
    assert url in CASES
    directory = source("beeline-ru.online")
    directory["rules"].reverse()
    data = {}
    assert layout_numbers(directory, url, "WordPress", data) == (PHONE, INVALID_PHONE)
    assert data["allowed_rows"] == {"А": 1, "Б": 2}


@pytest.mark.parametrize("url", sorted(RTK_LAYOUT))
def test_rtk_wordpress_uses_only_a_for_html(url):
    assert url in CASES
    home = "rtk-home.ru" in url
    directory = source("rtk-home.ru", " - 2") if home else source("rtk-ru.online")
    assert layout_numbers(directory, url, "WordPress", {}) == (PHONE,)
    directory["rules"][0]["geo"] = "other"
    with pytest.raises(Incomplete):
        layout_numbers(directory, url, "WordPress", {})


def test_direct_visits_use_context_only_for_known_profiles():
    directory = source("online-beeline.ru")
    assert layout_numbers(directory, ONLINE, "WordPress", {}) == (PHONE,)
    assert layout_numbers(directory, ONLINE, "Next", {}) == (INVALID_PHONE,)
    with pytest.raises(Incomplete):
        layout_numbers(directory, ONLINE, "unknown", {})
    with pytest.raises(Incomplete):
        layout_numbers(directory, ONLINE + "other", "Next", {})


@pytest.mark.parametrize("condition", ["duplicate", "empty", "missing", "traffic", "foreign"])
def test_invalid_catalog_cannot_give_a_green_result(condition):
    directory = source("beeline-ru.online")
    rules = directory["rules"]
    if condition == "duplicate":
        rules.append(dict(rules[1], row=3))
    elif condition == "empty":
        rules[1]["raw"] = ""
    elif condition == "missing":
        rules.pop()
    elif condition == "traffic":
        rules[1]["traffic"] = "контекст"
    elif condition == "foreign":
        rules[1]["domain"] = "other.invalid"
    with pytest.raises(Incomplete):
        layout_numbers(directory, WP, "WordPress", {})


def anchor(value, block="header", target=None, style=""):
    return (f'<{block}><a class="PHONE" href="tel:{target or value}">'
            f'<span class="phone-number" style="{style}">{value}</span></a></{block}>')


@pytest.fixture
def check(page, monkeypatch):
    monkeypatch.setattr(links, "TRACKING_WAIT_MS", 5)
    logs = []
    monkeypatch.setattr(links.allure, "attach", lambda text, *args: logs.append(text))

    def run(url, html, dom, fail=False):
        data = {}
        directory = source("rtk-home.ru", " - 2") if url == RTK else source("beeline-ru.online")
        page.set_content(dom)
        args = page, SimpleNamespace(text=lambda: html), CASES[url], None, data, directory
        if fail:
            with pytest.raises(AssertionError):
                links.check_links(*args)
        else:
            links.check_links(*args)
        for number in (PHONE, INVALID_PHONE):
            assert number not in json.dumps(data) and number not in logs[-1]
        return data, logs[-1]
    return run


@pytest.mark.parametrize("number", [PHONE, INVALID_PHONE], ids=["a", "b"])
def test_either_beeline_layout_is_valid(check, number):
    data, _ = check(WP, anchor(number), anchor(number))
    assert data["layout_status"] == "matched"
    assert data["matched_variants"] == (["А"] if number == PHONE else ["Б"])
    assert data["observed"][0]["change"] == "unchanged"


def test_beeline_wrong_or_mixed_numbers_fail(check):
    other = INVALID_PHONE[:-4] + PHONE[-4:]
    for html in (anchor(other), anchor(PHONE) + anchor(INVALID_PHONE, "footer"),
                 anchor(PHONE, target=INVALID_PHONE)):
        data, _ = check(WP, html, anchor(PHONE), fail=True)
        assert data["layout_status"] == "mismatch"


def test_rtk_tracking_is_reported_for_each_link(check):
    html = anchor(PHONE) + anchor(PHONE, "footer")
    dom = anchor(INVALID_PHONE) + anchor(PHONE, "footer")
    data, report = check(RTK, html, dom)
    header, footer = data["observed"]
    assert data["row"] == 1 and data["layout_status"] == "matched"
    assert header["visible"] and header["clickable"] and header["tracking_confirmed"]
    assert header["tracking_number"] == "…" + INVALID_PHONE[-4:]
    assert footer["change"] == "unchanged" and not footer["tracking_confirmed"]
    assert "подмена успешна" in report and "номер виден" in report


def test_rtk_b_in_source_is_not_tracking(check):
    data, report = check(RTK, anchor(INVALID_PHONE), anchor(PHONE), fail=True)
    assert data["layout_status"] == "mismatch" and data["layout_rows"] == [2]
    assert not data["observed"][0]["tracking_confirmed"] and "подмена успешна" not in report


@pytest.mark.parametrize("dom", [anchor(INVALID_PHONE, style="opacity:0"),
                                 anchor(INVALID_PHONE, target=PHONE)], ids=["invisible", "mismatched"])
def test_no_success_if_number_invisible_or_href_wrong(check, dom):
    data, report = check(RTK, anchor(PHONE), dom, fail=True)
    assert not data["observed"][0]["tracking_confirmed"]
    assert "подмена успешна" not in report and "ошибка проверки UI" in report


def test_hidden_header_keeps_layout_evidence(check):
    data, report = check(RTK, anchor(PHONE), '<div hidden>' + anchor(INVALID_PHONE) + '</div>', fail=True)
    assert data["layout_status"] == "matched" and data["missing_blocks"] == ["header"]
    assert "нет видимой ссылки" in report and "подмена успешна" not in report


def test_lost_footer_is_reported(check):
    data, report = check(RTK, anchor(PHONE) + anchor(PHONE, "footer"), anchor(PHONE), fail=True)
    assert data["missing_blocks"] == ["footer"] and "нет видимой ссылки" in report


def test_rtk_next_tracking_uses_connection_links_only(check):
    def markup(number):
        contact = (f'<a data-testid="rtk-phone-connect" href="tel:{number}">'
                   f'Подключение <span data-testid="rtk-connect-number">{number}</span></a>')
        support = f'<a data-testid="rtk-phone-support" href="tel:{INVALID_PHONE}">Поддержка</a>'
        return (f'<div data-testid="rtk-root"><header>{contact}{support}</header>'
                f'<footer>{support}{contact}</footer></div>')

    data, _ = check(RTK, markup(INVALID_PHONE), markup(PHONE))
    assert data["variant"] == "Б" and data["variant_signal"] == "RTK Next"
    assert data["profile"] == "RTK Next" and data["layout_status"] == "matched"
    assert [row["block"] for row in data["observed"]] == ["header", "footer"]
    assert all(row["tracking_confirmed"] for row in data["observed"])
    wrong, _ = check(RTK, markup(PHONE), markup(INVALID_PHONE), fail=True)
    assert wrong["layout_status"] == "mismatch"
    missing, _ = check(RTK, markup(INVALID_PHONE), markup(PHONE).split("<footer>")[0], fail=True)
    assert missing["missing_blocks"] == ["footer"]


@pytest.mark.parametrize("url", [RTK, RTK + "moskva"])
def test_rtk_home_profile_is_required_and_sheet_order_is_irrelevant(url):
    directory = source("rtk-home.ru", " - 2")
    directory["rules"].reverse()
    assert layout_numbers(directory, url, "WordPress", {}) == (PHONE,)
    assert layout_numbers(directory, url, "RTK Next", {}) == (INVALID_PHONE,)
    with pytest.raises(Incomplete):
        layout_numbers(directory, url, "unknown", {})
    directory["rules"][0]["geo"] = ""
    with pytest.raises(Incomplete):
        layout_numbers(directory, url, "RTK Next", {})


@pytest.mark.parametrize("url", [url for url in RTK_LAYOUT if "rtk-ru.online" in url])
def test_rtk_online_remains_a(url):
    assert layout_numbers(source("rtk-ru.online"), url, "RTK Next", {}) == (PHONE,)
