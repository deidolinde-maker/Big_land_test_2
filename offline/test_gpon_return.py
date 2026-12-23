"""GPON return and legacy inline form checks. Only local HTML, no live requests."""
from unittest.mock import Mock

import pytest
from playwright.sync_api import Error

from scenarios import mts_gpon_ab as gpon

ROOT = "https://mts-home-gpon.ru/"
CITY = ROOT + "moskva"
THANKS = ROOT + "tilda/form1/submitted"
LANDING = '<input class="checkaddress_address_phone">'
INLINE = """<form><input name="AddresStreet"><input name="AddresHouse">
    <input type="tel" name="Phone"><button class="undecided_address_button_send">Заказать</button></form>"""


@pytest.fixture
def page(browser):
    p = browser.new_context(service_workers="block").new_page()
    p.route("**/*", lambda r: r.fulfill(content_type="text/html", body=LANDING))
    p.set_default_timeout(1500)
    yield p
    p.context.close()


def test_interrupted_return_retries_only_navigation(page, monkeypatch):
    page.goto(THANKS)
    monkeypatch.setattr(page, "go_back", Mock(side_effect=Error("interrupted")))
    goto = page.goto
    calls = []

    def navigate(url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            raise Error("interrupted by chrome-error://chromewebdata/")
        return goto(url, **kwargs)

    monkeypatch.setattr(page, "goto", navigate)
    submit = Mock()
    monkeypatch.setattr(gpon, "submit_with_confirmation", submit)
    assert gpon.verify_thanks_close_and_return(page, CITY) == (True, "goto_return_url")
    assert calls == [CITY, CITY]
    submit.assert_not_called()


def test_permanent_return_failure_is_reported(page, monkeypatch):
    page.goto(THANKS)
    monkeypatch.setattr(page, "go_back", Mock(side_effect=Error("interrupted")))
    monkeypatch.setattr(gpon, "safe_goto", Mock(return_value=(False, True, "HTTP 503")))
    ok, reason = gpon.verify_thanks_close_and_return(page, CITY)
    assert not ok and "503" in reason


@pytest.mark.parametrize("target", [ROOT + "moskva-other", "https://wrong.invalid/moskva"])
def test_wrong_host_or_city_is_not_recovered_as_pass(page, target):
    page.goto(target)
    page.goto(THANKS)
    assert not gpon.verify_thanks_close_and_return(page, CITY, allow_root_return=True)[0]


@pytest.mark.parametrize("next_theme", [False, True])
def test_wait_for_return_and_reject_region_popup(page, next_theme):
    page._use_mts_next_locators = next_theme
    marker = ('<div data-form-placement="home-primary"><input data-testid="mts-address-street-input"></div>'
              if next_theme else LANDING)
    for region in (False, True):
        html = marker + ('<button id="yesButton">Да</button>' if region else '')
        page.route(CITY, lambda r: r.fulfill(content_type="text/html", body=html))
        page.goto(CITY)
        page.goto(THANKS)
        ok, detail = gpon.verify_thanks_close_and_return(page, CITY)
        assert ok is not region
        assert detail == "go_back" if ok else "region-popup" in detail


def test_delayed_undecided_requires_all_fields(page):
    page.goto(CITY)
    page.set_content(INLINE.replace('type="tel"', 'hidden type="tel"'))
    page.evaluate("setTimeout(() => document.querySelector('input[type=tel]').hidden = false, 350)")
    assert gpon._wait_for_undecided(page, CITY, 1500) is not None
    page.set_content(INLINE * 2)
    assert gpon._wait_for_undecided(page, CITY, 100) is None


@pytest.mark.parametrize("initial", [ROOT, THANKS])
def test_reopen_exact_city_before_undecided(page, monkeypatch, initial):
    page.goto(initial)
    page.set_content(INLINE)
    page.route(CITY, lambda r: r.fulfill(content_type="text/html", body=LANDING + INLINE))
    monkeypatch.setattr(gpon, "close_overlays", Mock())
    monkeypatch.setattr(gpon, "REALLY_SUBMIT", False)
    monkeypatch.setattr(gpon, "fill_form", Mock(return_value=True))
    monkeypatch.setattr(gpon, "submit_with_confirmation", Mock())
    assert gpon.process_inline_undecided_form(page, CITY)[:2] == (1, 0)
    assert page.url == CITY
    gpon.fill_form.assert_called_once()
    gpon.submit_with_confirmation.assert_not_called()


def test_missing_undecided_stays_missing_after_one_reload(page, monkeypatch):
    page.goto(CITY)
    monkeypatch.setattr(gpon, "_wait_for_undecided", Mock(return_value=None))
    monkeypatch.setattr(gpon, "safe_goto", Mock(return_value=(True, False, "")))
    monkeypatch.setattr(gpon, "close_overlays", Mock())
    assert gpon.process_inline_undecided_form(page, CITY) == (0, 0, None, set())
    gpon.safe_goto.assert_called_once()
    assert gpon._wait_for_undecided.call_count == 2
    page._use_mts_next_locators = True
    assert gpon.process_inline_undecided_form(page, CITY) == (0, 0, None, set())
    gpon.safe_goto.assert_called_once()


def test_failed_return_keeps_failure_and_reopens_card_for_second_service(page, monkeypatch):
    page.goto(CITY)
    for name in ("accept_cookie_banner", "close_mobile_burger_menu", "log_error"):
        monkeypatch.setattr(gpon, name, Mock())
    monkeypatch.setattr(gpon, "safe_goto", Mock(return_value=(True, False, "")))
    monkeypatch.setattr(gpon, "popup_click_settle_ms", lambda p: 0)
    monkeypatch.setattr(gpon, "REALLY_SUBMIT", True)
    monkeypatch.setattr(gpon, "detect_service_place_values", lambda form: ["В квартиру", "В частный дом"])
    monkeypatch.setattr(gpon.entries, "click", Mock())
    monkeypatch.setattr(gpon.entries, "wait_for_entry", Mock(return_value=("connection", Mock())))
    monkeypatch.setattr(gpon, "fill_form", Mock(return_value=True))
    monkeypatch.setattr(gpon, "find_submit", Mock(return_value=Mock()))
    monkeypatch.setattr(gpon, "submit_with_confirmation", Mock(return_value=True))
    monkeypatch.setattr(gpon, "verify_thanks_close_and_return",
                        Mock(side_effect=[(False, "unavailable"), (True, "go_back")]))
    monkeypatch.setattr(gpon.results, "event", Mock())
    entry = dict(trigger_kind="connection_card", form_hint="connection", text="подключить")
    gpon._run_popup_cycle(page, [entry], CITY, Mock(), expected_form_types={"connection"}, service_mode="all")
    assert [c.kwargs["service_place_value"] for c in gpon.fill_form.call_args_list] == [
        "В квартиру", "В частный дом"]
    assert gpon.entries.click.call_count == gpon.submit_with_confirmation.call_count == 2
    assert [c.args[0] for c in gpon.results.event.call_args_list] == [
        "confirmed", "return_failed", "confirmed"]


@pytest.mark.parametrize("mode", ["legacy", "next", "navigation_failed"])
def test_recover_undecided_in_same_context_without_touching_stuck_tab(page, monkeypatch, mode):
    page.goto(THANKS)
    monkeypatch.setattr(page, "go_back", Mock(side_effect=Error("timeout")))
    goto = gpon.safe_goto

    def navigate(target, url, **kwargs):
        if target is page or mode == "navigation_failed":
            return False, True, "timeout"
        return goto(target, url, **kwargs)

    monkeypatch.setattr(gpon, "safe_goto", navigate)
    assert not gpon.verify_thanks_close_and_return(page, CITY)[0]
    monkeypatch.setattr(page, "locator", Mock(side_effect=AssertionError("stale tab")))
    html = LANDING + INLINE if mode == "legacy" else "<input data-testid='mts-address-street-input'>"
    page.context.route("**/*", lambda r: r.fulfill(content_type="text/html", body=html))
    monkeypatch.setattr(gpon, "close_overlays", Mock())
    monkeypatch.setattr(gpon, "REALLY_SUBMIT", False)
    monkeypatch.setattr(gpon, "fill_form", Mock(return_value=True))
    monkeypatch.setattr(gpon, "submit_with_confirmation", Mock())
    result = gpon.process_inline_undecided_form(page, CITY)
    assert page.context.pages == [page]
    page.locator.assert_not_called()
    gpon.submit_with_confirmation.assert_not_called()
    if mode == "legacy":
        assert result[:2] == (1, 0)
        gpon.fill_form.assert_called_once()
        target, _, kind = gpon.fill_form.call_args.args
        assert target is not page and target.context is page.context and target.is_closed()
        assert kind == "undecided"
    else:
        assert result[:2] == (0, 1)
        gpon.fill_form.assert_not_called()
