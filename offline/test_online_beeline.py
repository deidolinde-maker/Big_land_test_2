"""Both online-beeline.ru desktop variants, entirely local HTML and no leads."""
from unittest.mock import Mock

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from config.url_loader import build_site_configs_from_brand_scope
from scenarios import beeline, beeline_next

URL = "https://online-beeline.ru/"
FORM = """<form><button type="button" aria-label="Город" onclick="void 0">Москва</button>
    <input aria-label="Улица"><input aria-label="Дом"><input type="tel" aria-label="Мобильный телефон">
    <button type="submit">проверить адрес</button></form>"""
NEXT = f"<main>{FORM}{FORM}</main>"
LEGACY = """<form><input class="checkaddress_address_street">
    <input class="checkaddress_address_house"><input type="tel" class="checkaddress_address_phone">
    <button class="checkaddress_address_button_send"></button></form>"""


@pytest.fixture
def landing(browser):
    page = browser.new_page(service_workers="block")
    page.set_default_timeout(1300)
    page.route("**/*", lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=NEXT))
    page.goto(URL)
    yield page
    page.context.close()


def test_domain_keeps_one_brand_case_and_original_ab_host():
    cases = build_site_configs_from_brand_scope(scope="beeline").values()
    cfg, = [case for case in cases if case["base_url"] == URL]
    assert cfg["_expected_form_types"] == ["checkaddress", "connection"]
    assert cfg["_expect_connection_cards"]
    assert beeline._is_beeline_internet_ab_url("https://beeline-internet.online/")
    assert not beeline._online_beeline_root("https://beeline-internet.online/")
    assert not beeline._online_beeline_root(URL + "thanks")
    assert not beeline._online_beeline_root("https://online-beeline.ru.invalid/")


def test_next_without_analytics_waits_for_handler_and_ignores_dialog(landing):
    landing.set_content(NEXT.replace(' onclick="void 0"', "") + f'<div role="dialog">{FORM}</div>')
    assert landing.evaluate("localStorage.length") == 0
    with pytest.raises(PlaywrightTimeout):
        beeline_next.online_version(landing, timeout_ms=120)
    landing.evaluate("""setTimeout(() => {
        document.querySelector('main button').onclick = () => {};
    }, 180)""")
    beeline._bind_online_version(landing)
    assert beeline_next.active(landing)
    assert beeline_next.inline(landing).evaluate("f => f === document.forms[0]")
    assert beeline._presence_check_one_form(landing, URL, "checkaddress")[0]


def test_legacy_with_stale_marker_does_not_use_next(landing):
    landing.evaluate("key => localStorage.setItem(key, '1')", beeline.BEELINE_NEXT_STORAGE_KEY)
    landing.set_content(LEGACY + f"<div hidden>{NEXT}</div>")
    beeline._bind_online_version(landing)
    assert not beeline_next.active(landing)
    assert beeline._online_beeline_root(URL + "?utm_source=test")
    assert landing._online_beeline_version == "WordPress"
    landing.set_content(NEXT)
    with pytest.raises(pytest.fail.Exception, match="сменилась версия"):
        beeline._bind_online_version(landing)


def test_ambiguous_and_missing_widgets_fail_closed(landing):
    landing.set_content(NEXT + LEGACY)
    with pytest.raises(RuntimeError, match="неоднозначная"):
        beeline_next.online_version(landing)
    landing.set_content(f'<main><div role="dialog">{FORM}</div></main>')
    with pytest.raises(PlaywrightTimeout):
        beeline_next.online_version(landing, timeout_ms=120)


def test_brand_entry_chooses_next_on_clean_url(landing, monkeypatch):
    monkeypatch.setattr(beeline, "submit_with_confirmation", Mock())
    assert beeline.safe_goto(landing, URL, retries=1)[0]
    assert beeline_next.active(landing)
    assert landing.url == URL
    beeline.submit_with_confirmation.assert_not_called()


@pytest.mark.parametrize("home,ok", [(NEXT, True), (LEGACY, False)])
def test_next_thanks_checks_actual_landing(landing, home, ok):
    landing._beeline_next = True
    landing.route(URL, lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=home))
    landing.goto(URL + "thanks")
    landing.set_content('<a href="/">на главную</a>')
    assert beeline.verify_thanks_close_and_return(landing, URL)[0] is ok


@pytest.mark.parametrize("codes,expected", [([404, 200], True), ([404, 404, 404], False)])
def test_wordpress_address_requires_real_suggestion(landing, codes, expected):
    landing.set_content("""
        <form><div id="house-list"><div class="autocomplete-item">1</div></div></form>
        <form id="active">
          <input name="house">
          <div id="house-list" onclick="this.dataset.picked = event.target.textContent"></div>
        </form>
        <script>
          document.querySelector('input').oninput = async e => {
            if (!e.target.value) return;
            const r = await fetch('/wp-admin/admin-ajax.php?action=cf7_proxy_houses&query=' + e.target.value);
            if (r.ok) document.querySelector('#active #house-list').innerHTML =
              '<div class="autocomplete-item">12</div><div class="autocomplete-item">1</div>';
          };
        </script>""")
    pending = codes.copy()
    landing.route("**/admin-ajax.php?*", lambda r: r.fulfill(status=pending.pop(0), body="{}"))
    form = landing.locator("#active")
    assert beeline._pick_online_suggestion(
        landing, form, form.locator("input"), "house", "1", timeout_ms=1500
    ) is expected
    assert not pending
    assert form.locator("#house-list").get_attribute("data-picked") == ("1" if expected else None)


def test_wordpress_failed_address_reopens_same_tariff_for_next_service(landing, monkeypatch):
    entry = {"text": "Подключить", "form_hint": "connection", "trigger_kind": "connection_card"}
    forms = [object(), object()]
    fill = Mock(return_value=False)
    locate = Mock()
    monkeypatch.setattr(beeline, "REALLY_SUBMIT", False)
    monkeypatch.setattr(beeline, "safe_goto", lambda *args: (True, False, ""))
    for name in ("log_error", "accept_cookie_banner", "close_mobile_burger_menu"):
        monkeypatch.setattr(beeline, name, Mock())
    monkeypatch.setattr(beeline, "popup_click_settle_ms", lambda page: 0)
    monkeypatch.setattr(beeline, "detect_service_place_values", lambda _: ["В квартиру", "В частный дом"])
    monkeypatch.setattr(beeline, "process_unexpected_auto_profit_popup", Mock(return_value=(False, True, "")))
    monkeypatch.setattr(beeline, "fill_form", fill)
    monkeypatch.setattr(beeline.entries, "click", Mock())
    monkeypatch.setattr(beeline.entries, "wait_for_entry", Mock(side_effect=[("connection", f) for f in forms]))
    success, failed, *_ = beeline._run_popup_cycle(
        landing, [entry, dict(entry, text="Другой тариф")], URL, locate,
        expected_form_types={"connection"}, service_mode="all")
    assert (success, failed) == (0, 2)
    assert [c.args[1] for c in locate.call_args_list] == [entry, entry]
    assert [c.args[1] for c in fill.call_args_list] == forms
    assert [c.kwargs["service_place_value"] for c in fill.call_args_list] == ["В квартиру", "В частный дом"]


@pytest.mark.parametrize("failures,expected", [(1, True), (3, True), (5, False)])
def test_next_404_only_recovers_wp_lookup(landing, monkeypatch, failures, expected):
    landing.set_content(LEGACY + """<div id="house-list"></div>
        <script>
         const form = document.querySelector('form');
         form.append(document.querySelector('#house-list'));
         form.querySelector('.checkaddress_address_house').oninput = async e => {
            if (!e.target.value) return;
            const r = await fetch('/wp-admin/admin-ajax.php?action=cf7_proxy_houses&query=' + e.target.value);
            if (r.ok) document.querySelector('#house-list').innerHTML =
                '<div class="autocomplete-item">1</div>';
         };
        </script>""")
    landing.context.add_cookies([dict(name="ab_assignment", value="wp", url=URL)])
    beeline._bind_online_version(landing)
    landing.context.clear_cookies(name="ab_assignment")
    observed = []

    def handle(route):
        assert route.request.method == "GET"
        observed.append("ab_assignment=wp" in (route.request.header_value("cookie") or ""))
        if len(observed) <= failures:
            return route.fulfill(status=404, content_type="text/html", headers={"vary": "RSC, Next-Router-State-Tree"})
        route.fulfill(json={"data": []})

    landing.route("**/admin-ajax.php?*", handle)
    monkeypatch.setattr(landing, "wait_for_timeout", lambda _: None)
    form = landing.locator("form")
    field = form.locator(".checkaddress_address_house")
    assert beeline._pick_online_suggestion(landing, form, field, "house", "1", timeout_ms=1500) is expected
    assert observed == [False] + [True] * (failures + int(expected) - 1)
