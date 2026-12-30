"""Three negative cases per registered URL, split by version only where required."""
import importlib

from playwright.sync_api import expect

from config.brand_scope import available_brand_scopes
from config.url_loader import build_site_configs_from_brand_scope
from landing_checks.registry import page_identity
from landing_checks.runtime import Case, Incomplete
from landing_checks.visibility import center_in_view, obstruction
from scenarios import beeline_next, form_entries, rtk_next
from validation.beeline_ab import FIELDS, ab_cases
from validation.config import NEGATIVE, PHONE_TEST_VALUE, STREET


def registry_cases(scope):
    if scope not in available_brand_scopes():
        raise ValueError("Неизвестная группа лендингов")
    brand = importlib.import_module("scenarios." + scope)
    if brand.PHONE_TEST_VALUE != PHONE_TEST_VALUE:
        raise ValueError("Проверьте согласованный тестовый номер бренда")
    sites = build_site_configs_from_brand_scope(scope=scope)
    result = ab_cases(sites) if scope == "beeline" else []
    versioned = {case.url for case in result}
    for url, site in sites.items():
        if url in versioned:
            continue
        if "checkaddress" not in site["_expected_form_types"]:
            raise ValueError("Нет зарегистрированной формы проверки адреса")
        name, region = page_identity(url, site)
        for field in FIELDS:
            result.append(Case(f"registry-{scope}-{name}-{field}", scope, url, region,
                               "checkaddress", "auto", "partial" if field == "phone" else "missing",
                               NEGATIVE, field))
    return result


def street_query(page, case):
    if case.profile != "auto" or case.region == "Москва":
        return STREET
    brand = importlib.import_module("scenarios." + case.scope)
    return brand._street_value_for_url(page)


def dismiss_overlays(page):
    if page.get_by_test_id("rtk-root").count():
        # Wait for hydration in active_widget before dismissing RTK dialogs.
        return
    if page.get_by_test_id("mts-address-street-input").count():
        if page.locator('[data-testid=cookie-ok-button], [data-testid=mts-city-selector-accept]').evaluate_all(
                "buttons => buttons.some(b => b.form && b.type === 'submit')"):
            raise Incomplete("Кнопка баннера МТС связана с отправкой формы")
        form_entries.dismiss_next_banners(page)
        return
    for selector in ("#yesButton",
                     ".popup-select-region__content-wrapper .popup__close"):
        button = page.locator(selector).filter(visible=True)
        if button.count() == 1 and not button.evaluate("e=>!!e.form"):
            button.click(timeout=3500)
    beeline_next.banners(page)


def resolved_url(page, case):
    actual = page.url.rstrip("/")
    if actual == case.url.rstrip("/"):
        return actual
    if (case.url == "https://t2-ru.online/" and actual == "https://t2-ru.online/moskva"
            and case.scope == "t2"):
        return actual
    raise Incomplete("Непредусмотренный переход на другую страницу")


SELECTORS = {
    "street": '.checkaddress_address_street,[name=AddresStreet],[name=Street],[data-testid=mts-address-street-input]',
    "house": '.checkaddress_address_house,[name=AddresHouse],[name=House],[data-testid=mts-address-house-input]',
    "phone": 'input[type=tel],input[name=Phone],[data-testid=mts-address-phone-input]',
    "submit": 'input[type=submit],button[type=submit],.checkaddress_address_button_send',
}


def active_widget(page, case):
    if case.scope == "rtk" and page.get_by_test_id("rtk-root").count():
        rtk_next.detect(page)
        if not rtk_next.active(page):
            raise Incomplete("RTK Next вне зарегистрированного домена")
        rtk_next.banners(page)
        form = page.locator(rtk_next.HOME).filter(visible=True)
        expect(form).to_have_count(1)
        fields = {name: form.get_by_test_id(f"rtk-{name}-input") for name in FIELDS}
        fields["submit"] = form.get_by_test_id("rtk-submit")
        for control in fields.values():
            expect(control).to_be_visible()
        if not fields["submit"].evaluate("b => b.form === b.closest('form') && b.type === 'submit'"):
            raise Incomplete("Не подтверждена кнопка активной формы")
        return "RTK Next", form, fields
    form = page.locator('form:visible:has(input[type=tel]:visible)').filter(
        has=page.locator(SELECTORS["street"]).filter(visible=True)).first
    expect(form).to_be_visible(timeout=12000)
    version = form.evaluate("""f => f.matches('.wpcf7-form') ? 'WordPress' :
        f.querySelector('[data-testid=mts-address-street-input]') ? 'MTS Next' :
        f.matches('.lead-form') ? 'WP Address' : 'unknown'""")
    if (version == "unknown" or version == "MTS Next" and case.scope != "mts_gpon_ab"
            or version == "WP Address" and case.scope != "mts_home_online_ab"):
        raise Incomplete("Неизвестный профиль активной формы")
    if version == "WordPress":
        page.wait_for_function("f => !!f.wpcf7?.schema", arg=form.element_handle(), timeout=18000)
    fields = {k: form.locator(selector).filter(visible=True) for k, selector in SELECTORS.items()}
    for item in fields.values():
        expect(item).to_have_count(1)
    if not fields["submit"].evaluate("b => b.form === b.closest('form') && b.type === 'submit'"):
        raise Incomplete("Не подтверждена кнопка активной формы")
    return version, form, fields


def click_position(button, data):
    # The address suggestions can cover the centre. Only click a visible part of this button.
    button.scroll_into_view_if_needed()
    if data["actual_version"] in ("MTS Next", "RTK Next"):
        data["submit_obstruction"] = obstruction(button)
        if data["submit_obstruction"]:
            center_in_view(button)
            data["submit_after_scroll"] = obstruction(button)
            if data["submit_after_scroll"]:
                data["reason"] = "Кнопка проверки адреса перекрыта после прокрутки"
                raise AssertionError(data["reason"])
        # Require a normal centre click, never search for a clickable edge.
        return None
    pos = button.evaluate("""b=>{
        const r=b.getBoundingClientRect();
        for (const y of [.5,.8,.2]) for(const x of [.5,.9,.1]){
            const dx=r.width*x, dy=r.height*y;
            if(b.contains(document.elementFromPoint(r.left+dx,r.top+dy))) return {x:dx,y:dy};
        }
    }""")
    if not pos:
        raise Incomplete("Кнопка проверки адреса перекрыта")
    return pos
