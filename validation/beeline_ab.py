"""Desktop negative checks for Beeline. Detect the server-assigned form before typing."""

from playwright.sync_api import expect

from config.url_loader import build_site_configs_from_brand_scope
from landing_checks.runtime import Case, Incomplete
from scenarios import beeline_next
from validation.config import NEGATIVE
from validation.flow import controls

# QA-confirmed applicability. Only the first two sites participate in the A/B test.
CONFIRMED = ("beeline-internet.online", "online-beeline.ru")
WP_ONLY = ("beeline-ru.pro",)
VERSIONS = ("WordPress", "Next")
SITE_VERSIONS = {**dict.fromkeys(CONFIRMED, VERSIONS), **dict.fromkeys(WP_ONLY, ("WordPress",))}
FIELDS = ("street", "house", "phone")


def ab_cases(sites=None):
    if sites is None:
        sites = build_site_configs_from_brand_scope(scope="beeline")
    result = []
    for host, versions in SITE_VERSIONS.items():
        url = "https://" + host + "/"
        if url not in sites:
            continue
        if "checkaddress" not in sites[url]["_expected_form_types"]:
            raise ValueError("Нет адресной формы в реестре Билайна")
        for version in versions:
            for field in FIELDS:
                result.append(Case(f"ab-{host}-{version}-{field}", "beeline", url, "Москва",
                                   "checkaddress", version, "partial" if field == "phone" else "missing",
                                   NEGATIVE, field))
    return result


def widget(page, version):
    if version == "WordPress":
        form, fields = controls(page)
        page.wait_for_function("f => !!f.wpcf7?.schema", arg=form.element_handle(), timeout=18000)
    else:
        form = beeline_next.inline(page)
        fields = {key: form.get_by_label(label, exact=True)
                  for key, label in zip(FIELDS, ("Улица", "Дом", "Мобильный телефон"))}
        fields["submit"] = form.locator(beeline_next.SUBMIT)
    for element in fields.values():
        expect(element).to_be_visible()
    if not fields["submit"].evaluate("e => e.type === 'submit' && e.form === e.closest('form')"):
        raise Incomplete("Не подтверждена кнопка активной формы")
    return form, fields


def run_variant(browser, case, attempts, data, capture, context_args=None):
    from validation.address_flow import run_validation
    if case not in ab_cases():
        raise Incomplete("Сценарий вне матрицы Билайна")
    run_validation(browser, case, attempts, data, capture, context_args)
