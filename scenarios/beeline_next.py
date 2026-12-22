"""Desktop address widgets on beeline-internet.online Next."""
import re

from playwright.sync_api import Error, expect

DIALOG = '[role="dialog"]:has(form input[aria-label="Мобильный телефон"])'
ADDRESS = 'form:has(input[aria-label="Улица"]):has(input[aria-label="Дом"]):has(input[type=tel])'
SUBMIT = 'button[type=submit]'


def active(page):
    return getattr(page, "_beeline_next", False) is True


def banners(page):
    for text in ("да", "ок"):
        button = page.get_by_role("button", name=re.compile(f"^{text}$", re.I)).filter(visible=True)
        if button.count() == 1:
            button.click(timeout=3500)


def inline(page):
    return page.locator(f'main {ADDRESS}:not([role=dialog] form)').filter(visible=True).first


def cards(page, mobile):
    # Keep the DOM ordinal to re-resolve the same button after navigation.
    css = "article button"
    nodes = page.locator(css).evaluate_all(
        """(buttons, mobile) => buttons.flatMap((b, i) => {
            if (b.closest(mobile) || b.closest('form') || b.disabled || !b.getClientRects().length
                || !/^подключить$/i.test(b.innerText.trim())) return [];
            return [{i, index: [...document.querySelectorAll('button')].indexOf(b)}];
        })""", mobile)
    return [dict(index=node["index"], css=css, css_nth=node["i"], text="подключить",
                 trigger_kind="connection_card", form_hint="connection", beeline_card=True)
            for node in nodes]


def fill(driver, page, form):
    try:
        for label, suggestions, value in (
            ("Улица", "Подсказки улиц", driver._street_value_for_url(page)),
            ("Дом", "Подсказки домов", "1"),
        ):
            field = form.get_by_label(label, exact=True)
            expect(field).to_be_enabled(timeout=driver.HOUSE_ENABLE_TIMEOUT_MS)
            field.fill(value)
            form.locator(f'ul[aria-label="{suggestions}"] li button').first.click(timeout=7000)
        phone = form.get_by_label("Мобильный телефон", exact=True)
        phone.click()
        phone.press_sequentially(driver.PHONE_TEST_VALUE, delay=driver.PHONE_INPUT_DELAY_MS)
        phone.blur()
        return driver.entries.address_ready(form.locator(SUBMIT), driver.PHONE_TEST_VALUE)
    except (Error, AssertionError):
        return False


def close(page):
    dialog = page.locator(DIALOG).filter(visible=True)
    if dialog.count():
        dialog.get_by_role("button", name="Закрыть", exact=True).click(timeout=5000)
        expect(dialog).to_have_count(0)
