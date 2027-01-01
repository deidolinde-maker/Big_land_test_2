"""Hermetic DOM regression tests. No navigation, credentials or real submit."""
import importlib
import json
from functools import partial
from unittest.mock import Mock

import pytest

from config.brand_scope import available_brand_scopes
from scenarios import form_entries as entries, mts_gpon_ab as gpon, mts_home_online_ab as home


@pytest.fixture
def page(browser):
    # Reuse pytest-playwright's session to avoid starting a nested sync loop.
    p = browser.new_page(service_workers="block")
    p.route("**/*", lambda r: r.abort())
    p.set_default_timeout(1200)
    yield p
    p.context.close()


def legacy(kind):
    return f"""<form>
        <input name="AddresStreet" class="{kind}_address_street">
        <input name="AddresHouse" class="{kind}_address_house">
        <input name="Phone" type="tel" class="{kind}_address_phone">
        <button type=submit class="{kind}_address_button_send">Подключить</button>
    </form>"""


def test_rtk_late_undecided_after_return(page, monkeypatch):
    from scenarios import rtk
    url = "https://rtk-ru.online/"
    page.route(url, lambda r: r.fulfill(content_type="text/html", body=legacy("checkaddress")))
    page.goto(url)
    page.evaluate("html => { setTimeout(() => document.body.insertAdjacentHTML('beforeend', html), 250) }",
                  legacy("undecided"))
    fill = Mock(return_value=True)
    monkeypatch.setattr(rtk, "fill_form", fill)
    monkeypatch.setattr(rtk, "REALLY_SUBMIT", False)
    assert rtk.process_inline_undecided_form(page, url)[:2] == (1, 0)
    fill.assert_called_once()
    assert fill.call_args.args[1].locator(".undecided_address_button_send").count() == 1
    assert rtk._wait_for_undecided(page, url + "rf", timeout_ms=0) is None
    page.evaluate("html => document.body.insertAdjacentHTML('beforeend', html)", legacy("undecided"))
    assert rtk._wait_for_undecided(page, url, timeout_ms=0) is None


@pytest.mark.parametrize("transport,status,redirect,expected", [
    ("ajax", "mail_sent", True, None),
    ("rest", "mail_sent", True, None),
    ("ajax", "mail_sent", False, "cf7_sent_without_thanks"),
    ("ajax", "validation_failed", False, "cf7_validation_failed"),
    ("ajax", "validation_failed", True, "cf7_validation_failed"),
    ("ajax", "failure", False, "cf7_http_503"),
    ("ajax", "failure", True, "cf7_http_503"),
    ("ajax", "private arbitrary message", False, "cf7_unknown_feedback"),
    ("ajax", "error", True, "cf7_ajax_rejected"),
    ("other", "mail_sent", True, "cf7_no_post"),
    ("schema", "mail_sent", False, "cf7_no_post"),
    ("foreign", "mail_sent", False, "cf7_no_post"),
    ("duplicate", "mail_sent", True, "cf7_duplicate_post"),
])
def test_beeline_cf7_confirmation(page, monkeypatch, transport, status, redirect, expected):
    from scenarios import beeline
    url = "https://beeline-ru.online/"
    ajax = "/wp-admin/admin-ajax.php?action=cf7_proxy_submit_transport&cf7_form_id=430&cf7_operation=feedback"
    endpoint = {
        "other": ajax.replace("430", "431"), "foreign": "https://other.test" + ajax,
        "schema": ajax.replace("feedback", "schema"),
        "rest": "/wp-json/contact-form-7/v1/contact-forms/430/feedback",
    }.get(transport, ajax)
    posts = []
    def handle(route):
        if route.request.method == "POST":
            posts.append(route.request.url)
            route.fulfill(status=503 if status == "failure" else 200, json={"data": {"status": status}},
                          headers={"Access-Control-Allow-Origin": "*"})
        else:
            route.fulfill(content_type="text/html", body=legacy("checkaddress"))
    page.route("**/*", handle)
    page.goto(url)
    page.locator("input[type=tel]").fill(beeline.PHONE_TEST_VALUE)
    page.evaluate("""({endpoint,redirect,duplicate}) => {
        const form = document.querySelector('form');
        form.insertAdjacentHTML('afterbegin','<input name="_wpcf7" type=hidden value=430>');
        window.clicks = 0;
        form.onsubmit = async e => {
            e.preventDefault();
            window.clicks++;
            await fetch(endpoint,{method:'POST'});
            if (duplicate) await fetch(endpoint,{method:'POST'});
            if (redirect) history.pushState({},'','/thanks');
        };
    }""", dict(endpoint=endpoint, redirect=redirect, duplicate=transport == "duplicate"))
    monkeypatch.setattr(beeline, "SUBMIT_CONFIRM_GRACE_MS", 0)
    monkeypatch.setattr(beeline, "_CF7_REDIRECT_GRACE_MS", 250)
    stage = Mock()
    monkeypatch.setattr(beeline.results, "stage", stage)
    assert beeline.submit_with_confirmation(page, page.locator("form"), "checkaddress",
                                            timeout_ms=550, attempts=2) is (expected is None)
    assert page.evaluate("window.clicks") == 1
    assert len(posts) == (2 if transport == "duplicate" else 1)
    if expected:
        stage.assert_called_once_with(expected)
    else:
        stage.assert_not_called()


def test_beeline_cf7_late_response_no_second_click(page, monkeypatch):
    from scenarios import beeline
    posts = []
    def handle(route):
        if route.request.method == "POST":
            posts.append(route)
        else:
            route.fulfill(content_type="text/html", body=legacy("checkaddress"))
    page.route("**/*", handle)
    page.goto("https://beeline-ru.online/")
    page.locator("input[type=tel]").fill(beeline.PHONE_TEST_VALUE)
    page.evaluate("""() => {
        document.querySelector('form').onsubmit = async event => {
            event.preventDefault();
            await fetch('/wp-json/contact-form-7/v1/contact-forms/430/feedback', {method:'POST'});
            history.pushState({}, '', '/thanks');
        };
    }""")
    def at_deadline(page, timeout_ms):
        page.wait_for_timeout(120)
        assert len(posts) == 1
        posts[0].fulfill(json={"status": "mail_sent"})
        return False
    monkeypatch.setattr(beeline, "wait_for_success_url", at_deadline)
    assert beeline._submit_cf7_address(page, page.locator("button"), "430", 100)
    assert len(posts) == 1 and page.url.endswith("/thanks")


@pytest.mark.parametrize("reply,expected", [
    ("", "cf7_empty_response"),
    ("0", "cf7_ajax_rejected"),
    ("-1", "cf7_ajax_rejected"),
    ("<html>private</html>", "cf7_html_response"),
    ("not-json-private", "cf7_invalid_json"),
    ('{"success":false,"data":{"message":"private"}}', "cf7_ajax_rejected"),
    ('{"data":{"message":"private"}}', "cf7_missing_status"),
    ('{"status":"mail_sent","contact_form_id":431}', "cf7_form_mismatch"),
    ('{"status":"mail_sent"}', None),
])
def test_beeline_cf7_completed_post_at_deadline(page, monkeypatch, capsys, reply, expected):
    from scenarios import beeline
    posts = []
    url = "https://beeline-ru.online/"
    endpoint = "/wp-admin/admin-ajax.php?action=cf7_proxy_submit_transport&cf7_form_id=430&cf7_operation=feedback"

    def respond(route):
        if route.request.method == "POST":
            posts.append(route.request.url)
            return route.fulfill(status=200, body=reply, content_type="application/json")
        route.fulfill(body=legacy("checkaddress"), content_type="text/html")

    page.route("**/*", respond)
    page.goto(url)
    page.locator("input[type=tel]").fill(beeline.PHONE_TEST_VALUE)
    page.evaluate("""endpoint => {
        document.querySelector('form').onsubmit = async event => {
            event.preventDefault();
            await (await fetch(endpoint, {method:'POST'})).text();
            window.done = true;
        };
    }""", endpoint)

    def at_deadline(page, timeout_ms):
        page.wait_for_function("window.done === true")
        if expected is None:
            page.evaluate("setTimeout(() => history.pushState({}, '', '/thanks'), 100)")
        return False

    monkeypatch.setattr(beeline, "wait_for_success_url", at_deadline)
    monkeypatch.setattr(beeline, "_CF7_REDIRECT_GRACE_MS", 1000 if expected is None else 150)
    attach = Mock()
    monkeypatch.setattr(beeline.allure, "attach", attach)
    stage = Mock()
    monkeypatch.setattr(beeline.results, "stage", stage)
    assert beeline._submit_cf7_address(page, page.locator("button"), "430", 100) is (expected is None)
    assert posts == [url.rstrip("/") + endpoint]
    attach.assert_called_once()
    report = json.loads(attach.call_args.args[0])
    assert report["transport"] == "ajax" and report["http"] == 200 and report["posts"] == 1
    assert report["thanks"] is (expected is None)
    assert report["response_ms"] >= 0
    assert "private" not in str(report) and beeline.PHONE_TEST_VALUE not in str(report)
    if expected:
        stage.assert_called_once_with(expected)
        assert page.url == url
    else:
        assert page.url == url + "thanks"
        stage.assert_not_called()
    assert "private" not in capsys.readouterr().out


def test_beeline_cf7_missing_id_does_not_fall_back_to_generic_submit(page, monkeypatch):
    from scenarios import beeline
    url = "https://beeline-ru.online/"
    page.route(url, lambda r: r.fulfill(body=legacy("checkaddress"), content_type="text/html"))
    page.goto(url)
    page.evaluate("""() => {
        window.clicked = false;
        document.querySelector('button').onclick = () => {window.clicked = true; return false};
    }""")
    assert page.evaluate("window.clicked") is False
    stage = Mock()
    monkeypatch.setattr(beeline.results, "stage", stage)
    assert not beeline.submit_with_confirmation(page, page.locator("form"), "checkaddress", attempts=2)
    assert not page.evaluate("window.clicked")
    stage.assert_called_once_with("cf7_missing_form_id")


@pytest.mark.parametrize("brand", available_brand_scopes())
def test_card_priority_and_mobile_exclusion(page, brand):
    driver = importlib.import_module("scenarios." + brand)
    page.set_content("""
        <button class="connection_address_card_button" hidden>Подключить</button>
        <button class="connection_address_card_button button-mobile">Подключить</button>
        <a class="connection_address_card_button button-mobile-application">Подключить</a>
        <div class="open-popup-mobile"><button>Подключить</button></div>
        <button class="connection_address_card_button" id="real">Подключить</button>
        <button class="connection_address_button">Подключить</button>
    """ + legacy("checkaddress"))
    found = driver.collect_popup_buttons(page)
    assert [(b["form_hint"], b["trigger_kind"]) for b in found] == [
        ("connection", "connection_card"), ("connection", "connection")]
    page.evaluate("document.body.prepend(document.createElement('button'))")
    assert entries.locate(page, found[0]).get_attribute("id") == "real"
    assert not driver.collect_popup_buttons(page, allowed_form_hints={"undecided"},
                                            include_generic_buttons=False)


@pytest.mark.parametrize("brand", available_brand_scopes())
def test_undecided_never_uses_first_checkaddress(page, brand, monkeypatch):
    driver = importlib.import_module("scenarios." + brand)
    if driver is gpon:
        # Static markup cannot change. Exercise the real selector without
        # waiting for a live page or navigating away from the fixture.
        monkeypatch.setattr(driver, "_wait_for_undecided", partial(driver._wait_for_undecided, timeout_ms=0))
        monkeypatch.setattr(driver, "safe_goto", Mock(return_value=(True, False, "")))
        monkeypatch.setattr(driver, "close_overlays", Mock())
    monkeypatch.setattr(driver, "fill_form", Mock(return_value=True))
    monkeypatch.setattr(driver, "submit_with_confirmation", Mock())
    monkeypatch.setattr(driver, "REALLY_SUBMIT", False)
    ordinary = legacy("checkaddress")
    target = legacy("undecided").replace("undecided_address_phone", "undecided_address_house")
    for markup in (ordinary, ordinary + target * 2, target.replace('type="tel"', 'type="hidden"'),
                   target.replace("undecided_address_button_send", "checkaddress_address_button_send")):
        page.set_content(markup)
        assert driver.process_inline_undecided_form(page, page.url)[:2] == (0, 0)
    driver.fill_form.assert_not_called()
    page.set_content(ordinary + '<div class="checkaddress-undecided">' + target + "</div>")
    assert driver.process_inline_undecided_form(page, page.url)[:2] == (1, 0)
    form = driver.fill_form.call_args.args[1]
    assert form.locator(driver.FORM_CONFIGS["undecided"]["house"]).count() == 1
    assert form.locator(driver.FORM_CONFIGS["undecided"]["phone"]).get_attribute("name") == "Phone"
    assert form.locator(".checkaddress_address_button_send").count() == 0
    driver.submit_with_confirmation.assert_not_called()


def next_form(place):
    return f"""<section data-form-placement="{place}"><form onsubmit="throw Error('unexpected submit')">
      <input data-testid="mts-address-street-input">
      <button type=button data-testid="mts-address-street-suggestion"
              onclick="this.form.querySelector('[name=house]').disabled=false">Street</button>
      <input data-testid="mts-address-house-input" name=house disabled>
      <button type=button data-testid="mts-address-house-suggestion"
              onclick="this.form.querySelector('[type=submit]').disabled=false">House</button>
      <input data-testid="mts-address-phone-input">
      <button type=submit disabled data-testid="mts-address-submit">Подключить</button>
    </form></section>"""


@pytest.mark.parametrize("testid,placement", entries.NEXT_PLACEMENTS.items())
def test_next_dialog_requires_correct_placement(page, testid, placement, monkeypatch):
    page._use_mts_next_locators = True
    monkeypatch.setattr(gpon, "PHONE_INPUT_DELAY_MS", 0)
    page.set_content(next_form("home-primary") + next_form("home-secondary") + f"""
        <button data-testid="{testid}" data-cta-kind="button"
                onclick="document.querySelector('dialog').showModal()">Подключить</button>
        <dialog>{next_form(placement)}<button data-testid=mts-overlay-close
                onclick="this.parentNode.close()">Close</button></dialog>""".replace(
                    "<dialog>", "<dialog role=dialog>"))
    entry, = gpon.collect_popup_buttons(page)
    assert entry["placement"] == placement
    assert (entry["trigger_kind"] == "connection_card") == (testid == "mts-tariff-card-connect")
    assert entries.wait_for_entry(gpon, page, entry, entry["form_hint"], 70) == (None, None)
    entries.click(page, entries.locate(page, entry), entry)
    wrong = dict(entry, placement="different")
    assert entries.wait_for_entry(gpon, page, wrong, "connection", 70) == (None, None)
    kind, form = entries.wait_for_entry(gpon, page, entry, entry["form_hint"], 500)
    assert kind == entry["form_hint"]
    assert gpon.fill_form(page, form, kind)
    assert all(not x.input_value() for x in page.locator("body > section input").all())
    entries.close_next(page)
    assert not page.locator("dialog").is_visible()


def test_next_inline_is_primary_only(page, monkeypatch):
    page._use_mts_next_locators = True
    page.set_content(next_form("home-secondary") + next_form("home-primary"))
    monkeypatch.setattr(gpon, "REALLY_SUBMIT", False)
    monkeypatch.setattr(gpon, "PHONE_INPUT_DELAY_MS", 0)
    assert gpon.process_checkaddress_form(page, page.url)[:2] == (1, 0)
    assert not any(x.input_value() for x in page.locator("[data-form-placement=home-secondary] input").all())
    assert gpon.process_inline_connection_form(page, page.url)[:2] == (0, 0)
    assert gpon.process_inline_undecided_form(page, page.url)[:2] == (0, 0)


def test_home_card_cannot_fall_back_to_visible_inline_form(page):
    page._use_mts_online_locators = True
    fields = """<form data-address-form><input name=Street><input name=House>
        <input type=tel name=Phone><button data-lead-submit>Send</button></form>"""
    page.set_content(fields + """<div class=TariffCard><button data-modal-open=address
        data-modal-title="Test plan">Подключить</button></div>""")
    entry, = home.collect_popup_buttons(page)
    assert entry["trigger_kind"] == "connection_card"
    entries.click(page, entries.locate(page, entry), entry)
    assert entries.wait_for_entry(home, page, entry, "connection", 80) == (None, None)
    page.set_content(fields + '<div class="Backdrop is-open"><div class=AddressModal>Test plan'
                     + fields + '</div></div>')
    kind, form = entries.wait_for_entry(home, page, entry, "connection", 500)
    assert kind == "connection"
    assert form.evaluate("f=>!!f.closest('.AddressModal')")


@pytest.mark.parametrize("brand", available_brand_scopes())
def test_card_suite_uses_real_card_and_never_submits_twice(page, brand, monkeypatch):
    driver = importlib.import_module("scenarios." + brand)
    html = legacy("checkaddress") + """
        <button class=connection_address_button>Подключить</button>
        <button class="connection_address_card_button button-mobile">Подключить</button>
        <button class=connection_address_card_button
                onclick="document.querySelector('#card').hidden=false">Подключить</button>
        <div id=card hidden>""" + legacy("connection") + "</div>"

    def load(*args, **kwargs):
        page.set_content(html)
        return True, False, ""

    for name in ("accept_cookie_banner", "close_mobile_burger_menu", "close_popup_or_page",
                 "dismiss_region_popup", "log_error"):
        monkeypatch.setattr(driver, name, Mock())
    monkeypatch.setattr(driver, "safe_goto", load)
    monkeypatch.setattr(driver, "popup_click_settle_ms", lambda _: 1)
    monkeypatch.setattr(driver, "popup_wait_timeout_ms", lambda _: 400)

    def fill_card(page, form, kind, **kwargs):
        assert kind == "connection"
        if brand == "mts":
            card = kwargs["card"]
            card.street, card.house = driver._street_value_for_url(page), "1"
            form.locator("[name=AddresStreet]").fill(card.street)
            form.locator("[name=AddresHouse]").fill(card.house)
            form.locator("[name=Phone]").fill(driver.PHONE_TEST_VALUE)
        return True

    monkeypatch.setattr(driver, "fill_form", fill_card)
    monkeypatch.setattr(driver, "submit_with_confirmation", Mock(return_value=True))
    monkeypatch.setattr(driver, "verify_thanks_close_and_return", Mock(return_value=(True, "")))
    driver.run_form_oriented_scenario(page, {
        "base_url": "https://local.invalid/", "_primary_form": "connection",
        "_requested_form_suite": "connection_cards", "_expected_form_types": ["connection"],
    })
    driver.submit_with_confirmation.assert_called_once()
    container = driver.submit_with_confirmation.call_args.args[1]
    assert container.locator(".connection_address_button_send").count() == 1


def test_card_presence_rejects_inline_connection_and_mobile_only(page):
    page.set_content(legacy("connection") +
                     '<button class="connection_address_card_button open-popup-mobile">Подключить</button>')
    assert not gpon._presence_check_one_form(page, page.url, "connection_cards")[0]
    page.set_content(legacy("connection") +
                     '<button class="connection_address_card_button">Подключить</button>')
    assert not gpon._presence_check_one_form(page, page.url, "connection_cards")[0]


def test_next_waits_for_title_and_rejects_wrong_speed(page):
    page._use_mts_next_locators = True
    page.set_content('<div role="dialog"><h3>Loading</h3>' + next_form("tariff-card") + '</div>')
    entry = dict(placement="tariff-card", tariff=["Test plan", "100"])
    page.evaluate("""() => {
        setTimeout(() => document.querySelector('h3').innerText = 'Test plan 100', 120);
    }""")
    assert entries.wait_for_entry(gpon, page, entry, "connection", 1400)[0] == "connection"
    page.locator("h3").evaluate("el => el.innerText = 'Test plan 1000'")
    assert entries.wait_for_entry(gpon, page, entry, "connection", 100) == (None, None)


def test_gpon_next_footer_is_not_an_open_city_dialog(page):
    page._use_mts_next_locators = True
    footer = """<footer><button data-testid="mts-footer-city-button"
                aria-label="Выбрать город. Текущий город: г. Москва">Москва</button></footer>"""
    page.set_content(footer + '<input data-testid="mts-select-region-search" hidden>')
    assert gpon.detect_visible_region_popup(page) is None
    page.set_content(footer + '<div role="dialog"><button>Выбрать город</button></div>')
    assert gpon.detect_visible_region_popup(page) == "button:has-text('Выбрать город')"


@pytest.mark.parametrize("testid", ["mts-city-selector-accept", "mts-select-region-search"])
def test_gpon_next_visible_city_overlay_is_still_an_error(page, testid):
    page._use_mts_next_locators = True
    page.set_content(f'<div role="dialog"><input data-testid="{testid}"></div>')
    assert gpon.detect_visible_region_popup(page) == f"[data-testid={testid}]"


def test_gpon_legacy_city_control_and_region_popup(page):
    page.set_content('<button class="autocomplete-city-change button-select-city '
                     'checkaddress_address_button_change_city">Выбрать город</button>')
    assert gpon.detect_visible_region_popup(page) is None
    page.set_content('<button id="yesButton">Да</button>')
    assert gpon.detect_visible_region_popup(page) == "#yesButton"


def test_inline_address_is_scoped_to_one_visible_form(page):
    page.set_content('<section><div hidden>' + legacy("checkaddress") + '</div>'
                     + legacy("undecided") + legacy("checkaddress") * 2 + '</section>')
    form = entries.inline_address_form(page)
    assert form.count() == 1 and form.evaluate("el => el === document.forms[2]")
    form.evaluate("f => { f.classList.add('wpcf7-form'); f.onsubmit = e => e.preventDefault() }")
    submit = form.locator("[type=submit]")
    page.locator("form").last.locator("input[type=tel]").fill(gpon.PHONE_TEST_VALUE)
    assert not entries.address_ready(submit, gpon.PHONE_TEST_VALUE)
    form.locator("input[type=tel]").fill(gpon.PHONE_TEST_VALUE)
    assert entries.address_ready(submit, gpon.PHONE_TEST_VALUE)
    form.evaluate("f => f.insertAdjacentHTML('beforeend','<input name=Phone type=hidden>')")
    assert not entries.address_ready(submit, gpon.PHONE_TEST_VALUE)


def test_beeline_next_only_card_opens_scoped_address_widget(page):
    from scenarios import beeline, beeline_next
    page._beeline_next = True
    form = """<form><input aria-label="Улица"><input aria-label="Дом">
        <input type=tel aria-label="Мобильный телефон"><button type=submit>Заявка</button></form>"""
    page.set_content(f"""<main>{form}{form}
        <button>подключить</button>
        <article class="button-mobile"><button>подключить</button></article>
        <article><button onclick="document.querySelector('dialog').showModal()">подключить</button></article>
        <dialog role=dialog>{form}<button aria-label=Закрыть onclick="this.parentNode.close()"></button></dialog>
        </main>""")
    entry, = beeline.collect_popup_buttons(page, allowed_form_hints={"connection"})
    assert entry["trigger_kind"] == "connection_card"
    assert entries.wait_for_entry(beeline, page, entry, "connection", 100) == (None, None)
    entries.click(page, entries.locate(page, entry), entry)
    kind, active = entries.wait_for_entry(beeline, page, entry, "connection", 800)
    assert kind == "connection"
    assert active.evaluate("el => !!el.closest('dialog')")
    assert beeline_next.inline(page).evaluate("el => el === document.forms[0]")
    beeline_next.close(page)
    assert not page.locator("dialog").is_visible()


def test_beeline_next_region_check_ignores_inline_city_but_not_dialog(page):
    from scenarios import beeline

    page._beeline_next = True
    city = '<button aria-label="Москве — выбрать город">Москве</button>'
    page.set_content(f"<main>{city}<h2>{city}</h2></main>")
    assert beeline.detect_visible_region_popup(page) is None
    for action in (city, "<button>Выбрать город</button>"):
        page.set_content(f'<main>{city}</main><div role="dialog">{action}</div>')
        assert beeline.detect_visible_region_popup(page) is not None
    page.set_content("<button>Выбрать город</button>")
    assert beeline.detect_visible_region_popup(page) is not None


def test_beeline_recovers_only_test_phone_and_keeps_cf7_guard(page):
    from scenarios import beeline

    page.set_content(legacy("checkaddress").replace("<form>", '<form class="wpcf7-form">'))
    phone = page.locator("input[type=tel]")
    phone.fill(beeline.PHONE_TEST_VALUE[:-1])
    assert beeline._ensure_address_phone(phone)
    assert entries.address_ready(page.locator("button"), beeline.PHONE_TEST_VALUE)
    phone.evaluate("el => el.oninput = () => { el.value = '' }")
    assert beeline._ensure_address_phone(phone)
    phone.evaluate("el => { el.value = '' }")
    assert not beeline._ensure_address_phone(phone)
    assert not entries.address_ready(page.locator("button"), beeline.PHONE_TEST_VALUE)


def test_beeline_mask_replaces_a_full_incorrect_number(page):
    from scenarios import beeline

    page.set_content(legacy("checkaddress").replace("<form>", '<form class="wpcf7-form">'))
    phone = page.locator("input[type=tel]")
    phone.evaluate("""(field, digits) => {
        const stale = '+7' + digits.slice(0, -1) + ((Number(digits.at(-1)) + 1) % 10);
        field.value = stale;
        field.oninput = evt => {
            if (evt.data !== '+7' + digits) field.value = stale;
        };
    }""", beeline.PHONE_TEST_VALUE)
    assert not entries.address_ready(page.locator("button"), beeline.PHONE_TEST_VALUE)
    assert beeline._ensure_address_phone(phone)
    assert entries.address_ready(page.locator("button"), beeline.PHONE_TEST_VALUE)


def test_next_card_waits_for_handler_and_checks_tariff(page):
    from scenarios import beeline

    page._beeline_next = True
    page.set_content("""<main>
        <article><h3>Дом</h3><button>Подключить</button></article>
        <dialog role="dialog"><h3>Дом</h3>
        <form><input aria-label="Улица"><input aria-label="Дом">
        <input type=tel aria-label="Мобильный телефон"></form></dialog>
        </main>""")
    entry, = beeline.collect_popup_buttons(page, allowed_form_hints={"connection"})
    button = entries.locate(page, entry)
    button.evaluate("""el => {
        window.clicks = 0;
        el.addEventListener('click', () => window.clicks++);
        setTimeout(() => el.onclick = () => document.querySelector('dialog').showModal(), 450);
    }""")
    entries.click(page, button, entry)
    assert page.evaluate("window.clicks") == 1
    assert entries.wait_for_entry(beeline, page, entry, "connection", 500)[0] == "connection"
    page.locator("dialog h3").evaluate("el => el.textContent = 'Другой тариф'")
    with pytest.raises(AssertionError):
        entries.wait_for_entry(beeline, page, entry, "connection", 150)


def test_next_first_card_failure_cannot_be_hidden_by_another_tariff(page, monkeypatch):
    from scenarios import beeline

    page._beeline_next = True
    page.set_content("""<article><button onclick="void 0">Подключить</button></article>
        <article><button onclick="void 0">Подключить</button></article>""")
    buttons = beeline.collect_popup_buttons(page, allowed_form_hints={"connection"})
    assert len(buttons) == 2
    monkeypatch.setattr(beeline, "safe_goto", lambda *args: (True, False, ""))
    monkeypatch.setattr(beeline, "log_error", Mock())
    monkeypatch.setattr(beeline, "close_mobile_burger_menu", Mock())
    monkeypatch.setattr(beeline, "popup_click_settle_ms", lambda page: 0)
    wait = Mock(return_value=(None, None))
    monkeypatch.setattr(entries, "wait_for_entry", wait)
    success, failed, reason, *_ = beeline._run_popup_cycle(
        page, buttons, "https://beeline-internet.online/", entries.locate,
        expected_form_types={"connection"})
    assert (success, failed) == (0, 1)
    assert "popup_not_found" in reason
    wait.assert_called_once()
