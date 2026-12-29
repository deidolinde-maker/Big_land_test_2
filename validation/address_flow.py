"""One observed interaction per negative case. Never intercept or repeat a submission."""
import re
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error, TimeoutError as PlaywrightTimeout, expect

from landing_checks.runtime import Incomplete
from scenarios import beeline_next
from validation.beeline_ab import CONFIRMED, widget
from validation.config import MISSING
from validation.flow import fill_phone
from validation.registry import (active_widget, click_position, dismiss_overlays, resolved_url,
                                 street_query)
from validation.user_flow import Observation, test_number, verify_result, wait_for_result


def options(form, key):
    if form.get_attribute("data-testid") == "rtk-home-first-form":
        return form.get_by_test_id(f"rtk-{key}-list").get_by_test_id("rtk-suggestion").filter(visible=True)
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


def enter_phone(field, case, number, data, observer):
    if case.scope not in ("mts", "mts_gpon_ab"):
        fill_phone(field, case, number, data)
        return
    observer.verify()
    expect(field).to_be_editable()
    field.click()
    # WordPress inserts "+7 (" on focus. Select-all/backspace leaves that
    # prefix selected and the mask consumes the first digit when replacing it.
    if re.sub(r"\D", "", field.input_value()) not in ("", "7"):
        raise Incomplete("До ввода в поле уже есть номер")
    data["phone_entries"] = 1
    field.press_sequentially(number, delay=95)
    before = re.sub(r"\D", "", field.input_value())
    field.press("Tab")
    field.page.wait_for_timeout(250)
    value = field.input_value()
    digits = re.sub(r"\D", "", value)
    allowed = (number, "7" + number)
    data["phone_before_blur"] = dict(digits=len(before), retained=before in allowed)
    data["phone_after_blur"] = dict(digits=len(digits), retained=digits in allowed,
                                    masked=re.sub(r"\d", "*", value)[:32])
    if case.field == "phone":
        data["partial_entered"] = before in allowed
    if before not in allowed or digits not in allowed:
        data["reason"] = ("Маска изменила номер при вводе" if before not in allowed
                          else "Маска изменила номер после выхода из поля")
        raise AssertionError(data["reason"])


def verify_phone(field, number, data):
    digits = re.sub(r"\D", "", field.input_value())
    if digits not in (number, "7" + number):
        if data.get("phone_entries"):
            data["phone_final_digits"] = len(digits)
            data["reason"] = "Номер изменился после заполнения формы"
            raise AssertionError(data["reason"])
        raise Incomplete("Маска изменила тестовый номер")


STREET_RESPONSE_MS = 18000
STREET_RENDER_MS = 5000


def choose_barnaul_street(form, field, case, data):
    """Observe the Barnaul CF7 proxy and the matching option in this form only."""
    query = street_query(form.page, case)
    origin = urlsplit(case.url)
    city = origin.hostname.split(".")[0]
    trace = data["street_lookup"] = {"request_seen": False}

    def matches(request):
        url = urlsplit(request.url)
        params = parse_qs(url.query)
        return (request.method == "GET" and url[:2] == origin[:2]
                and url.path == "/wp-admin/admin-ajax.php"
                and params.get("action") == ["cf7_proxy_streets"]
                and params.get("query") == [query])

    def record(request):
        if matches(request):
            trace["request_seen"] = True

    def fail(reason):
        data["reason"] = reason
        raise AssertionError(reason)

    page = form.page
    page.on("request", record)
    try:
        with page.expect_response(lambda r: matches(r.request), timeout=STREET_RESPONSE_MS) as pending:
            type_value(field, query)
            if field.input_value() != query:
                fail("Поле улицы изменило введённый запрос")
        response = pending.value
    except PlaywrightTimeout:
        if trace["request_seen"]:
            raise Incomplete("Нет ответа на запрос подсказок улицы") from None
        fail("После ввода улицы запрос подсказок не появился")
    finally:
        page.remove_listener("request", record)

    trace["http_status"] = response.status
    if not response.ok:
        fail("Ошибка сервиса подсказок улицы")
    try:
        payload = response.json()
    except (Error, ValueError):
        fail("Не удалось прочитать ответ подсказок улицы")
    if (not isinstance(payload, dict) or payload.get("error") or payload.get("success") is False
            or not isinstance(payload.get("data"), list)):
        fail("Некорректный ответ подсказок улицы")
    rows = payload["data"]
    trace["count"] = len(rows)
    street_ids = set()
    for row in rows:
        street = row.get("data") if isinstance(row, dict) else None
        if (isinstance(street, dict) and street.get("region_url") == city
                and query.casefold() in str(street.get("full", "")).casefold()
                and re.fullmatch(r"[1-9]\d*", str(street.get("street_id")))):
            street_ids.add(str(street["street_id"]))
    trace["matches"] = len(street_ids)
    if not street_ids:
        fail("Нет подходящей улицы в ответе для выбранного города")
    option = (form.locator("#street-list .autocomplete-item").filter(visible=True)
              .filter(has_text=query).filter(has_text=case.region).first)
    try:
        expect(option).to_be_visible(timeout=STREET_RENDER_MS)
    except AssertionError:
        fail("Улица есть в ответе, но нет подсказки в форме")
    if field.input_value() != query:
        fail("Запрос улицы изменился до выбора подсказки")
    option.click()
    selected = form.locator('[name="IStreet"]')
    try:
        expect(selected).to_have_value(re.compile("^(?:" + "|".join(sorted(street_ids)) + ")$"))
        expect(field).to_have_value(re.compile(re.escape(query), re.I))
    except AssertionError:
        fail("Выбранная улица не соответствует подсказкам")
    trace["selected"] = True


def choose(form, fields, key, version, case):
    field = fields[key]
    type_value(field, street_query(form.page, case) if key == "street" else "1")
    option = options(form, key).first
    try:
        expect(option).to_be_visible(timeout=14000)
    except AssertionError:
        raise Incomplete("Не появилась подсказка " + ("улицы" if key == "street" else "дома")) from None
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
    try:
        with form.page.expect_response(lambda r: lookup_matches(r, key), timeout=18000) as pending:
            type_value(fields[key], MISSING[key])
    except PlaywrightTimeout:
        raise Incomplete("Тайм-аут поиска " + ("улицы" if key == "street" else "дома")) from None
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
        enter_phone(fields["phone"], case, number, data, observer)
    if key != "street":
        if version == "WordPress" and urlsplit(case.url).hostname == "barnaul.mts-home.online":
            choose_barnaul_street(form, fields["street"], case, data)
        else:
            choose(form, fields, "street", version, case)
    if key == "phone":
        choose(form, fields, "house", version, case)
        enter_phone(fields["phone"], case, number, data, observer)
    else:
        enter_absent(form, fields, key, data)
    page.wait_for_timeout(450)
    verify_phone(fields["phone"], number, data)
    if key != "street" and not fields["street"].input_value().strip():
        raise Incomplete("Не сохранилась улица")
    if key == "phone" and not fields["house"].input_value().strip():
        raise Incomplete("Не сохранился дом")
    verify_active()
    if version == "WordPress":
        data["cf7_schema_count"] = len(observer.cf7_schemas)
        observer.prepare(fields, case)
        data["cf7_transport"] = sorted(route for route, key in observer.schema_routes
                                       if key == observer.endpoint)
    observer.verify()
    button = fields["submit"]
    data.update(stage="validation", disabled_before=button.is_disabled(), clicked=False)
    try:
        if not data["disabled_before"]:
            position = click_position(button, data)
            button.click(trial=True, position=position, timeout=4500)
            verify_active()
            verify_phone(fields["phone"], number, data)
            observer.verify()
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
                if case.scope in ("mts", "mts_gpon_ab"):
                    # Next can render editable fields before the region prompt and mask hydrate.
                    try:
                        page.wait_for_load_state("load", timeout=6000)
                    except PlaywrightTimeout:
                        data["load_pending"] = True
                dismiss_overlays(page)
                version, form, fields = active_widget(page, case)
                if case.scope in ("mts", "mts_gpon_ab"):
                    dismiss_overlays(page)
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
