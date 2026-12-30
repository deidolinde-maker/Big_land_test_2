"""MTS card payload checks and only-before-submit recovery on local HTML."""
from unittest.mock import Mock

import pytest

from scenarios import mts
from scenarios.mts_timing import timed


@pytest.fixture
def card(browser):
    page = browser.new_page(service_workers="block")
    page.route("**/*", lambda route: route.abort())
    page.set_default_timeout(1500)
    page.set_content("""
        <form onsubmit="event.preventDefault(); window.clicks++">
            <input name="AddresStreet" value="Ленина пр-кт">
            <input name="AddresHouse" value="31">
            <input name="Phone" type="tel">
            <input name="Place" type="radio" value="В квартиру" checked>
            <button class="connection_address_button_send">Отправить</button>
        </form><script>window.clicks = 0</script>
    """)
    form = page.locator("form")
    form.locator("[name=Phone]").fill("+7" + mts.PHONE_TEST_VALUE)
    yield page, form, form.locator("button"), mts.CardSelection("В квартиру", "Ленина пр-кт", "31")
    page.context.close()


@pytest.mark.parametrize("field,changed", [("AddresStreet", ""), ("AddresHouse", "1")])
def test_card_recovers_once_before_click(card, field, changed, monkeypatch):
    page, form, button, selected = card
    assert not mts._card_issue(button, selected)
    control = form.locator(f"[name={field}]")
    previous = control.input_value()
    control.fill(changed)
    assert mts._card_issue(button, selected) == field

    def restore(*args, **kwargs):
        assert kwargs["card"] is selected
        assert args[4] == selected.service
        control.fill(previous)
        return True

    monkeypatch.setattr(mts, "fill_form", Mock(side_effect=restore))
    assert mts._prepare_card(page, form, button, selected, False)
    mts.fill_form.assert_called_once()
    assert page.evaluate("clicks") == 0


def test_incomplete_phone_and_duplicate_payload(card):
    page, form, button, selected = card
    form.locator("[name=Phone]").fill("+7" + mts.PHONE_TEST_VALUE[:-1])
    assert mts._card_issue(button, selected) == "Phone"
    assert mts._prepare_card(page, form, button, selected, False)
    assert not mts._card_issue(button, selected)
    form.evaluate("f => f.append(f.elements.Phone.cloneNode())")
    assert not mts._prepare_card(page, form, button, selected, False)
    assert page.evaluate("clicks") == 0


def test_duplicate_place_blocks_card_before_click(card):
    page, form, button, selected = card
    form.evaluate("""f => {
        const second = document.createElement('input');
        second.type = 'hidden';
        second.name = 'Place';
        second.value = 'В частный дом';
        f.append(second);
    }""")
    assert mts._card_issue(button, selected) == "Place"
    assert not mts.submit_with_confirmation(page, form, "connection", card=selected)
    assert page.evaluate("clicks") == 0


def test_persistent_address_error_or_late_reset_blocks_click(card, monkeypatch):
    page, form, button, selected = card
    form.locator("[name=AddresStreet]").fill("")
    monkeypatch.setattr(mts, "fill_form", Mock(return_value=True))
    assert not mts._prepare_card(page, form, button, selected, False)
    mts.fill_form.assert_called_once()
    assert not mts.submit_with_confirmation(page, form, "connection", card=selected)
    assert page.evaluate("clicks") == 0


def test_missing_confirmation_does_not_duplicate_card(card, monkeypatch):
    page, form, _, selected = card
    monkeypatch.setattr(mts, "wait_for_cf7_feedback_status", Mock(return_value=""))
    monkeypatch.setattr(mts, "wait_for_success_url", Mock(return_value=False))
    assert not mts.submit_with_confirmation(page, form, "connection", attempts=2, card=selected)
    assert page.evaluate("clicks") == 1


def test_timeout_logged_without_field_values(capsys):
    with pytest.raises(TimeoutError):
        with timed("navigation"):
            raise TimeoutError(mts.PHONE_TEST_VALUE)
    out = capsys.readouterr().out
    assert "start navigation" in out and "TimeoutError navigation elapsed_ms=" in out
    assert mts.PHONE_TEST_VALUE not in out


def test_unconfirmed_service_is_not_repeated_on_another_card(card, monkeypatch):
    page, form, button, _ = card
    for name in ("accept_cookie_banner", "close_mobile_burger_menu", "log_error"):
        monkeypatch.setattr(mts, name, Mock())
    monkeypatch.setattr(mts, "safe_goto", Mock(return_value=(True, False, "")))
    monkeypatch.setattr(mts, "popup_click_settle_ms", lambda p: 0)
    monkeypatch.setattr(mts, "REALLY_SUBMIT", True)
    monkeypatch.setattr(mts.entries, "click", Mock())
    monkeypatch.setattr(mts.entries, "wait_for_entry", Mock(return_value=("connection", form)))
    monkeypatch.setattr(mts, "fill_form", Mock(return_value=True))
    monkeypatch.setattr(mts, "_prepare_card", Mock(return_value=True))
    monkeypatch.setattr(mts, "submit_with_confirmation", Mock(return_value=False))
    entries = [dict(trigger_kind="connection_card", form_hint="connection", text=t)
               for t in ("Подключить", "Узнать подробнее")]
    outcome = mts._run_popup_cycle(page, entries, "https://local.invalid/", lambda *_: button,
                                   expected_form_types={"connection"}, service_mode="all")
    assert outcome[:2] == (0, 1)
    mts.submit_with_confirmation.assert_called_once()
