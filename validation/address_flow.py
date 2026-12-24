"""One observed interaction per negative case. No request routing or retries after input."""
import re
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error, expect

from landing_checks.runtime import Incomplete
from scenarios import beeline_next
from validation.beeline_ab import CONFIRMED, widget
from validation.config import MISSING
from validation.flow import fill_phone
from validation.registry import (active_widget, click_position, dismiss_overlays, resolved_url,
                                 street_query)
from validation.user_flow import Observation, test_number, verify_result, wait_for_result


def options(form, key):
    return form.locator(f"#{key}-list .autocomplete-item, #{key}-list li, "
                        f"[data-testid=mts-address-{key}-suggestion], .{key}-results .address-item, "
                        "[class*=suggestions] li button, .autocomplete-item, "
                        'ul[aria-label*="Подсказки"] li button, [role=option]').filter(visible=True)


def type_value(field, value):
    expect(field).to_be_editable()
    field.click()
    if field.input_value():
        field.press("Control+a")
        field.press("Backspace")
    field.press_sequentially(value, delay=55)


def choose(form, fields, key, version, case):
    field = fields[key]
    type_value(field, street_query(form.page, case) if key == "street" else "1")
    option = options(form, key).first
    expect(option).to_be_visible(timeout=7000)
    option.click()
    expect(field).to_have_value(re.compile(r"\S"))
    if version == "WordPress":
        expect(form.locator(f'[name="I{key.title()}"]')).to_have_value(re.compile(r"^[1-9]\d*$"))


def lookup_matches(response, key):
    url = urlsplit(response.url)
    params = parse_qs(url.query)
    if key not in (url.path + str(params.get("action", ""))).lower():
        return False
    if any(values == [MISSING[key]] for values in params.values()):
        return True
    if response.request.method == "POST":
        try:
            payload = response.request.post_data_json
        except (Error, ValueError):
            return False
        query = payload.get("query_data", payload) if isinstance(payload, dict) else {}
        return isinstance(query, dict) and query.get("query") == MISSING[key]
    return False


def enter_absent(form, fields, key, data):
    with form.page.expect_response(lambda r: lookup_matches(r, key), timeout=10000) as pending:
        type_value(fields[key], MISSING[key])
    response = pending.value
    data["lookup_status"] = response.status
    payload = response.json() if response.ok else None
    if isinstance(payload, dict) and not payload.get("error") and payload.get("success") is not False:
        payload = payload.get("data")
    if payload != []:
        raise Incomplete("Не подтверждена пустая выдача для введённого значения")
    data["suggestions"] = 0
    expect(options(form, key)).to_have_count(0)
    fields[key].press("Tab")
    if not form.evaluate("""(f,k) => [...f.querySelectorAll('input[type=hidden]')].every(e =>
            !['i'+k,k+'_id'].includes(e.name.toLowerCase()) || !e.value || e.value==='0')""", key):
        raise Incomplete("Остался выбранный адрес")


def messages(form):
    # Only the current form. A hidden CF7 tip or a red border alone is insufficient.
    return form.evaluate(r"""f => [...new Set([...f.querySelectorAll(
        '.no-results,.wpcf7-not-valid-tip,.wpcf7-response-output,[role=alert],[class*=error i],[data-testid*=error i],.form-error'
    )].filter(e=>!e.querySelector('input,button') && e.offsetWidth && e.offsetHeight &&
        e.checkVisibility({opacityProperty:true,visibilityProperty:true}) &&
        getComputedStyle(e).color!=='rgba(0, 0, 0, 0)' && getComputedStyle(e).fontSize!=='0px'
    ).map(e=>e.innerText.trim().replace(/\s+/g,' ').replace(/\d/g,'*').slice(0,150)).filter(Boolean))]""")


class Monitor(Observation):
    """Observe CF7 and native/fetch submissions without blocking requests."""
    def request(self, request):
        size = len(self.events)
        super().request(request)
        url = urlsplit(request.url)
        if (not self.interacting or len(self.events) != size or request.method != "POST"
                or url[:2] != self.origin or re.fullmatch(r"/api/address/(?:streets|houses?)/?", url.path)):
            return
        self.events.append(dict(method=request.method, transport=request.resource_type))
        self.attempt_details.append(dict(kind="unknown_post", same_origin=True, blocked=False))


def exercise(page, case, observer, data, capture, form, fields):
    version, key = data["actual_version"], case.field
    original_form = form.element_handle()

    def verify_active():
        if resolved_url(page, case) != data["resolved_url"] or not form.evaluate(
                "(f,original) => f === original && f.isConnected", original_form):
            raise Incomplete("Смена страницы или формы во время проверки")
        if case.profile != "auto" and beeline_next.online_version(page) != version:
            raise Incomplete("Смена версии во время проверки")

    data["stage"] = "input"
    number = test_number(case)
    if key != "phone":
        fill_phone(fields["phone"], case, number, data)
    if key != "street":
        choose(form, fields, "street", version, case)
    if key == "phone":
        choose(form, fields, "house", version, case)
        fill_phone(fields["phone"], case, number, data)
    else:
        enter_absent(form, fields, key, data)
    page.wait_for_timeout(450)
    if re.sub(r"\D", "", fields["phone"].input_value()) not in (number, "7"+number):
        raise Incomplete("Маска изменила тестовый номер")
    if key != "street" and not fields["street"].input_value().strip():
        raise Incomplete("Не сохранилась улица")
    if key == "phone" and not fields["house"].input_value().strip():
        raise Incomplete("Не сохранился дом")
    verify_active()
    if version == "WordPress":
        observer.prepare(fields, case)
    observer.verify()
    button = fields["submit"]
    data.update(stage="validation", disabled_before=button.is_disabled(), clicked=False)
    try:
        if not data["disabled_before"]:
            position = click_position(button)
            button.click(trial=True, position=position, timeout=4500)
            verify_active()
            data["clicked"] = True
            button.click(position=position, timeout=4500)
        wait_for_result(button, observer, data)
        if data["form_result"] not in ("invalid", "no_submit"):
            verify_result(data)
        for _ in range(10):
            page.wait_for_timeout(200)
            data["messages"] = messages(form)
            if data["messages"]:
                break
        data["visible_error"] = bool(data["messages"])
        data["disabled_after"] = button.is_disabled()
        if not data["clicked"] and not data["disabled_after"]:
            raise Incomplete("Кнопка стала доступна")
        if not data["visible_error"]:
            data["reason"] = "Нет видимого сообщения о валидации"
            raise AssertionError(data["reason"])
    finally:
        if form.is_visible():
            capture(form.screenshot(timeout=4000, style="""
                input:not([type=submit]),textarea{-webkit-text-fill-color:transparent!important;caret-color:transparent!important}
                a[href^='tel:']{visibility:hidden!important}"""))
    verify_active()
    if form.get_attribute("data-status") == "sent":
        raise AssertionError("Форма подтвердила отправку")
    observer.verify()
    if data["form_result"] == "no_submit" and observer.events:
        raise Incomplete("Запоздалый запрос без подтверждённого результата")


def run_validation(browser, case, attempts, data, capture, context_args=None):
    test_number(case)
    data.update(url=case.url, field=case.field, target=case.profile, versions=[], user_flow=True,
                case_id=case.id, clicked=False, stage="version", brand=case.scope, region=case.region,
                form=case.form, action=case.action, expected=case.expected)
    args = {k: v for k, v in (context_args or {}).items()
            if k not in ("storage_state", "extra_http_headers") and not k.startswith("record_video")}
    if urlsplit(case.url).hostname not in CONFIRMED:
        attempts = 1
    for _ in range(attempts):
        context = browser.new_context(**args)
        observer = Monitor(context, case.url)
        try:
            page = context.new_page()
            page.set_default_timeout(7000)
            response = page.goto(case.url, wait_until="domcontentloaded", timeout=35000)
            if not response or not response.ok:
                raise Incomplete("Страница недоступна")
            resolved_url(page, case)
            if case.profile == "auto":
                dismiss_overlays(page)
                version, form, fields = active_widget(page, case)
                data["versions"].append(version)
            else:
                try:
                    version = beeline_next.online_version(page, timeout_ms=12000)
                except (RuntimeError, Error):
                    data["versions"].append("unknown")
                    continue
                data["versions"].append(version)
                if version != case.profile:
                    continue
                dismiss_overlays(page)
                form, fields = widget(page, version)
            data.update(actual_version=version, resolved_url=resolved_url(page, case))
            observer.interacting = True
            exercise(page, case, observer, data, capture, form, fields)
            return
        finally:
            context.close()
            data.update(attempts=observer.events, attempt_details=observer.attempt_details)
            observer.verify()
    raise Incomplete("Целевая версия не получена в чистых сессиях")
