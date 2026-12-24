"""Observe the active form without replacing its submission or validation logic."""
import re
from urllib.parse import parse_qs, urlsplit

import allure
from playwright.sync_api import TimeoutError as PlaywrightTimeout, expect

from landing_checks.runtime import Incomplete, Unavailable
from validation.config import MISSING


def enter_missing(form, fields, key, guard, data):
    data["stage"] = "lookup"
    field = fields[key]
    expect(field).to_be_editable()
    candidate = MISSING[key]
    parent = form.locator('input[name=IStreet]').input_value() if key == "house" else None

    def matches(response):
        url = urlsplit(response.url)
        params = parse_qs(url.query)
        return (url[:2] == guard.origin and response.request.method == "GET"
                and url.path.rstrip("/") == f"/wp-json/cf7proxy/v1/{key}s"
                and params.get("query") == [candidate]
                and (parent is None or params.get("street_id") == [parent]))

    try:
        with form.page.expect_response(matches, timeout=8000) as pending:
            if data.get("user_flow"):
                field.click()
                field.press_sequentially(candidate, delay=60)
            else:
                field.fill(candidate)
        reply = pending.value
        data["lookup_status"] = reply.status
        payload = reply.json() if reply.ok else None
    except (PlaywrightTimeout, ValueError):
        raise Unavailable("Не подтверждён ответ подсказок для введённого значения") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list) or payload.get("error"):
        raise Unavailable("Нет достоверного списка адресов")
    data["suggestions"] = len(payload["data"])
    if data["suggestions"]:
        raise Incomplete("Введённое значение нашлось в подсказках")
    expect(form.locator(f"#{key}-list .autocomplete-item:visible")).to_have_count(0)
    if data.get("user_flow"):
        field.press("Tab")
    else:
        field.blur()
    expect(form.locator(f"input[name=I{key.title()}]")).to_have_value(re.compile(r"^0?$"))
    data["id_clear"] = True


def visual_state(field):
    # An aria attribute alone is not a visible highlight. A hidden or empty tip is not text.
    return field.evaluate("""el => {
        const css = getComputedStyle(el);
        const wrap = el.closest('.wpcf7-form-control-wrap') || el.parentElement;
        const errors = wrap === el.form ? [] :
            [...wrap.querySelectorAll('.wpcf7-not-valid-tip,[role=alert],.error-message')];
        for (const id of (el.getAttribute('aria-errormessage') || '').split(' ')) {
            const node = id && document.getElementById(id);
            if (node && el.form.contains(node)) errors.push(node);
        }
        const visible = node => {
            if (!node.innerText.trim() || !node.getClientRects().length) return false;
            const style = getComputedStyle(node);
            if (style.visibility !== 'visible' || style.color === 'rgba(0, 0, 0, 0)' ||
                style.fontSize === '0px' || !node.offsetWidth || !node.offsetHeight) return false;
            return node.checkVisibility({opacityProperty:true,visibilityProperty:true});
        };
        return {
            invalid:el.matches(':invalid,.wpcf7-not-valid,[aria-invalid=true]'),
            empty:!el.value, visible_error:errors.some(visible),
            locked:el.disabled || el.readOnly,
            general_error_visible:[...el.form.querySelectorAll(
                '.wpcf7-response-output, [role=alert], .error-message, .form-error'
            )].some(node => !node.closest('.wpcf7-form-control-wrap') && visible(node)),
            error_in_dom:errors.some(n => !!n.textContent.trim()),
            border:parseFloat(css.borderTopWidth)>0 && css.borderTopStyle!=='none' ? css.borderTop : '',
            outline:css.outlineStyle==='none'?'':css.outline,
            shadow:css.boxShadow, background:css.backgroundColor
        };
    }""")


def is_highlighted(state, baseline):
    # Removing an error border, outline or shadow restores the normal appearance.
    return (any(state[k] not in ("", "none") and state[k] != baseline[k]
                for k in ("border", "outline", "shadow")) or
            (state["background"] != baseline["background"] and state["invalid"]
             and state.get("locked") == baseline.get("locked")))


def ui_feedback(lit, tips, general):
    """Accept visible error feedback anywhere in the same active form."""
    return dict(highlighted=bool(lit), highlighted_fields=list(lit),
                visible_error=bool(tips or general), error_fields=list(tips),
                general_error_visible=bool(general))


def observe(field, baseline):
    state = visual_state(field)
    state["highlighted"] = is_highlighted(state, baseline)
    return state


def capture(field, title):
    shot = field.screenshot(style="input { -webkit-text-fill-color: transparent!important; caret-color: transparent!important }")
    allure.attach(shot, title, allure.attachment_type.PNG)


def check_negative(fields, case, guard, data, baseline):
    field, submit = fields[case.field], fields["submit"]
    data["stage"] = "negative"
    page = field.page
    page.wait_for_timeout(500)
    data["baseline"] = baseline[case.field]
    data["before_input"] = data.get("house_after_street_selection", baseline[case.field])
    data["after_blur"] = observe(field, baseline[case.field])
    capture(field, "Поле после снятия фокуса")
    guard.verify()
    data["disabled_before"] = submit.is_disabled()
    data["clicked"] = False
    user_flow = data.get("user_flow", False)
    if not data["disabled_before"]:
        if user_flow:
            guard.prepare(fields, case)
        submit.click()
        data["clicked"] = True
    if user_flow:
        from validation.user_flow import wait_for_result, verify_result
        wait_for_result(submit, guard, data)
        if data["form_result"] in ("navigation", "sent"):
            verify_result(data)
    # A single visible message is enough, even when errors appear in sequence.
    for _ in range(10):
        page.wait_for_timeout(200)
        states = {k: observe(fields[k], initial) for k, initial in baseline.items()}
        feedback = ui_feedback([k for k, state in states.items() if state["highlighted"]],
                               [k for k, state in states.items() if state["visible_error"]],
                               any(state["general_error_visible"] for state in states.values()))
        if feedback["visible_error"]:
            break
    data.update(feedback, fields_after=states, field_state=states[case.field],
                client_blocked=not guard.events, disabled_after=submit.is_disabled())
    capture(field, "Поле после проверки формы")
    guard.verify()
    if user_flow:
        verify_result(data)
    if not data["disabled_after"] and not data["clicked"]:
        raise Incomplete("Кнопка стала доступна после проверки")
    if not data["visible_error"]:
        data["reason"] = "В активной форме нет видимого сообщения об ошибке валидации"
        raise AssertionError(data["reason"])
