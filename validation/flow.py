import re
from urllib.parse import urlsplit

import allure
from playwright.sync_api import Error, TimeoutError as PlaywrightTimeout, expect

from landing_checks.runtime import Incomplete, Unavailable
from scenarios import beeline_next, form_entries
from validation.negative import check_negative, enter_missing, visual_state
from validation.config import (EDIT, FIELDS, HOUSE, HOUSE_OPTION, INVALID_PHONE, PHONE, STREET,
                               STREET_OPTION, cases)


def execute(group, case_id, run):
    case = next(c for c in cases(group) if c.id == case_id)
    run(case, lambda page, response, guard, data: validate(page, guard, case, data))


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


def select(form, fields, key, *, keyboard=False):
    value, pattern = (STREET, STREET_OPTION) if key == "street" else (HOUSE, HOUSE_OPTION)
    field = fields[key]
    expect(field).to_be_editable()
    field.fill("")
    if keyboard:
        field.click()
        field.press_sequentially(value, delay=65)
    else:
        field.fill(value)
    option = form.locator(f"#{key}-list .autocomplete-item").filter(
        has_text=re.compile(pattern, re.I), visible=True)
    try:
        expect(option).to_have_count(1, timeout=6000)
    except AssertionError:
        raise Unavailable("Нет однозначной адресной подсказки") from None
    option.click()
    hidden = form.locator(f'input[name="I{key.title()}"]')
    expect(hidden).to_have_value(re.compile(r"^[1-9]\d*$"))
    assert field.input_value().strip()


def phone_value(case):
    if case.field != "phone":
        return PHONE
    if case.action == "invalid":
        number = INVALID_PHONE
        if not re.fullmatch(r"[0-9]{10}", number) or number == PHONE:
            raise Incomplete("Не задан согласованный недопустимый номер CL-003")
        return number
    return PHONE[:-1] if case.action == "partial" else ""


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


def check_reset(form, fields, data, previous_street=None):
    try:
        expect(fields["house"]).not_to_be_editable()
        expect(fields["house"]).to_have_value("")
        for key in ("IHouse", "IStreet"):
            expect(form.locator(f'input[name="{key}"]')).to_have_value(re.compile(r"^(?:0)?$"))
    finally:
        # Keep only booleans. Never attach the selected address IDs.
        data["address_state"] = form.evaluate("""(f, old) => {
            const e = f.elements, house = f.querySelector('.checkaddress_address_house');
            return {house_empty: !house.value, house_locked: house.disabled || house.readOnly,
                    house_id_clear: ['', '0'].includes(e.IHouse.value),
                    street_id_clear: ['', '0'].includes(e.IStreet.value),
                    old_street_retained: !!old && old === e.IStreet.value,
                    street_id_enabled: !e.IStreet.matches(':disabled')};
        }""", previous_street)


def check_block(form, fields, case, guard, data):
    target = fields[case.field]
    submit = fields["submit"]
    disabled = submit.is_disabled()
    data["disabled_before"] = disabled
    data["invalid_before"] = target.evaluate("e => e.matches(':invalid,.wpcf7-not-valid,[aria-invalid=true]')")
    guard.verify()
    if not disabled:
        submit.click()
    data["clicked"] = not disabled
    form.page.wait_for_timeout(600)
    # Native validity, a marked field or a message in that field's CF7 wrapper.
    error = target.locator("xpath=ancestor::*[contains(@class,'wpcf7-form-control-wrap')][1]").locator(
        ".wpcf7-not-valid-tip:visible, [role=alert]:visible")
    state = target.evaluate("""el => ({
        invalid: el.matches(':invalid,.wpcf7-not-valid,[aria-invalid=true]'),
        empty: !el.value, editable: !el.disabled && !el.readOnly
    })""")
    data.update(field_state=state, visible_error=bool(error.count()), disabled_after=submit.is_disabled())
    guard.verify()
    if case.action == "unselected":
        if disabled:
            raise AssertionError("Нельзя проверить ошибку при нажатии")
        expect(error.first).to_be_visible(timeout=2500)
        assert error.first.inner_text().strip()
        data["visible_error"] = True
    assert state["invalid"] or data["visible_error"] or data["disabled_after"]


def validate(page, guard, case, data):
    user_flow = data.get("user_flow", False)
    if user_flow:
        from validation.user_flow import test_number
        number = test_number(case)
    else:
        number = phone_value(case)
    live = urlsplit(page.url).hostname != "127.0.0.1"
    if live:
        data["stage"] = "load"
        try:
            page.wait_for_load_state("load", timeout=35000)
        except PlaywrightTimeout:
            raise Unavailable("Не завершилась загрузка формы") from None
    beeline_next.banners(page)
    expect(page.locator("header #city").filter(visible=True).first).to_have_text(case.region)
    form, fields = controls(page)
    if live and not form.evaluate("""f => {
        const u = new URL(f.action);
        return !!window.wpcf7 && u.origin === location.origin && u.pathname === location.pathname
            && !u.search && f.querySelector('input[name=_wpcf7]').value.length > 0;
    }"""):
        raise Incomplete("Не подтверждён обработчик CF7 текущей страницы")
    if live:
        key = form.locator("input[name=_wpcf7]").input_value()
        data["cf7_ready"] = key in guard.cf7_schemas and form.evaluate("f => !!f.wpcf7?.schema")
        if not data["cf7_ready"]:
            raise Unavailable("Не загрузилась схема проверяемой формы CF7")
    guard.verify()
    guard.interacting = True
    data["stage"] = "address"
    try:
        negative = case.action in ("missing", "partial")
        if negative:
            baseline = {key: visual_state(fields[key]) for key in ("street", "house", "phone")}
        if case.action == "missing":
            fill_phone(fields["phone"], case, number, data)
            if case.field == "house":
                select(form, fields, "street", keyboard=user_flow)
                expect(fields["house"]).to_be_editable()
                # Selecting the street may immediately mark the still-empty house.
                data["house_after_street_selection"] = visual_state(fields["house"])
                if not data["house_after_street_selection"]["invalid"]:
                    baseline["house"] = data["house_after_street_selection"]
            enter_missing(form, fields, case.field, guard, data)
            if case.field == "street":
                check_reset(form, fields, data)
            else:
                expect(form.locator('input[name="IStreet"]')).to_have_value(re.compile(r"^[1-9]\d*$"))
            check_negative(fields, case, guard, data, baseline)
            return
        previous_street = None
        if case.action == "unselected":
            # The suggestion panel covers the phone input on desktop.
            fill_phone(fields["phone"], case, number, data)
        if case.field != "street" or case.action == "edit":
            select(form, fields, "street", keyboard=user_flow)
            if case.field != "house":
                select(form, fields, "house", keyboard=user_flow)
            else:
                expect(fields["house"]).to_be_editable()
                expect(fields["house"]).to_have_value("")
        elif case.action == "unselected":
            fields["street"].fill(STREET)
            expect(form.locator("#street-list .autocomplete-item").first).to_be_visible()
        else:
            expect(fields["street"]).to_have_value("")
        data["stage"] = "phone"
        if case.action != "unselected":
            fill_phone(fields["phone"], case, number, data)
        if case.action == "edit":
            previous_street = form.locator('input[name="IStreet"]').input_value()
            fields["street"].fill(EDIT)
            fields["street"].blur()
        if case.field == "street":
            data["stage"] = "address-reset"
            check_reset(form, fields, data, previous_street)
            data["address_reset"] = True
        if case.field == "phone":
            for name in ("IHouse", "IStreet"):
                expect(form.locator(f'input[name="{name}"]')).to_have_value(re.compile(r"^[1-9]\d*$"))
        if negative:
            check_negative(fields, case, guard, data, baseline)
            return
        data["stage"] = "validation"
        check_block(form, fields, case, guard, data)
        if case.field == "street":
            check_reset(form, fields, data, previous_street)
        if case.action == "unselected":
            data["stage"] = "reselect"
            select(form, fields, "street")
            expect(fields["house"]).to_be_editable()
            data["house_enabled_after_reselect"] = True
    finally:
        try:
            image = form.screenshot(timeout=2500, mask=[form.locator("input:not([type=hidden]), textarea, a")],
                                    style="* {color:transparent !important; text-shadow:none !important}")
            allure.attach(image, "Форма после действия", allure.attachment_type.PNG)
        except Error:
            data["screenshot"] = "unavailable"
            if not guard.events:
                raise Incomplete("Нет снимка формы после действия") from None
