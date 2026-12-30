import re

from playwright.sync_api import expect

from landing_checks.runtime import Incomplete
from scenarios import form_entries
from validation.config import FIELDS


def controls(page):
    form = form_entries.inline_address_form(page)
    if not form.count() or not form.evaluate("""f => f.matches('form.wpcf7-form[method=post]')
            && f.querySelector('input[name=_wpcf7]') !== null"""):
        raise Incomplete("Не подтверждён адаптер WordPress CF7")
    fields = {name: form.locator(FIELDS[name]) for name in ("street", "house", "phone", "submit")}
    for key, field in fields.items():
        expect(field).to_be_visible()
        if key != "submit":
            assert field.evaluate("el => el.required || el.getAttribute('aria-required') === 'true'")
    assert fields["submit"].evaluate("""el => el.type === 'submit' &&
        el.form === el.closest('form') && el.form.method === 'post'""")
    return form, fields


def fill_phone(field, case, number, data):
    if case.field != "phone" or case.action != "omit":
        field.click()
        if number:
            field.press_sequentially(number, delay=50)
        if case.action == "partial":
            entered = re.sub(r"\D", "", field.input_value())
            data["partial_entered"] = entered in (number, "7" + number)
            if not data["partial_entered"]:
                raise Incomplete("Не удалось ввести номер без последней цифры")
        if data.get("user_flow"):
            field.press("Tab")
        else:
            field.blur()
    digits = re.sub(r"\D", "", field.input_value())
    data["phone_after_blur"] = {"digits": len(digits), "retained": digits in (number, "7" + number),
                                "masked": re.sub(r"\d", "*", field.input_value())[:32]}
    if case.field != "phone":
        assert data["phone_after_blur"]["retained"]
    if not number:
        assert digits in ("", "7")
