"""No production traffic. Exercise the real planner and input logic on synthetic forms."""
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from config.brand_scope import available_brand_scopes, load_brand_scope_urls
from landing_checks.run import plan
from landing_checks.runtime import Incomplete
from offline import test_beeline_ab as fixtures
from validation.address_flow import run_validation
from validation.registry import registry_cases, resolved_url
from validation.user_flow import test_number as number_for


def test_daily_matrix():
    runs = list(plan("validation", "registry"))
    assert {r[0] for r in runs} == set(available_brand_scopes())
    cases = [c for scope, target, batch in runs for c in batch]
    assert len(cases) == len({c.id for c in cases}) == 120
    assert all(c.scope == scope for scope, _, batch in runs for c in batch)
    urls = {url for scope in available_brand_scopes() for url in load_brand_scope_urls(scope)}
    assert len(urls) == 38 and {c.url for c in cases} == urls
    for url in urls:
        count = 2 if urlsplit(url).hostname in {"online-beeline.ru", "beeline-internet.online"} else 1
        assert Counter(c.field for c in cases if c.url == url) == {
            "street": count, "house": count, "phone": count}
    with pytest.raises(Incomplete):
        number_for(replace(cases[-1], url="https://example.invalid/"))


def test_only_observed_region_redirect_is_allowed():
    case = next(c for c in registry_cases("t2") if c.url == "https://t2-ru.online/")
    page = SimpleNamespace(url="https://t2-ru.online/moskva")
    assert resolved_url(page, case) == page.url
    page.url = "https://t2-ru.online/thanks"
    with pytest.raises(Incomplete):
        resolved_url(page, case)


@pytest.mark.parametrize("scope,version", [
    ("rtk", "WordPress"), ("mts_home_online_ab", "WP Address"), ("mts_gpon_ab", "MTS Next"),
])
@pytest.mark.parametrize("field", ["street", "house", "phone"])
def test_registry_form(browser, monkeypatch, scope, version, field):
    case = next(c for c in registry_cases(scope) if c.field == field)
    if version == "WP Address":
        html = (fixtures.NEXT.replace("<form>", '<form class="lead-form">')
                .replace('aria-label="Улица"', 'name="Street"')
                .replace('aria-label="Дом"', 'name="House"'))
        monkeypatch.setattr(fixtures, "NEXT", html)
    elif version == "MTS Next":
        html = (fixtures.NEXT.replace('aria-label="Улица"', 'data-testid="mts-address-street-input"')
                .replace('aria-label="Дом"', 'data-testid="mts-address-house-input"'))
        monkeypatch.setattr(fixtures, "NEXT", html)
    sent, images, data = [], [], {}
    fake = fixtures.synthetic(browser, ["WordPress" if version == "WordPress" else "Next"], sent)
    run_validation(fake, case, 6, data, images.append)
    assert data["clicked"] and len(images) == 1 and data["versions"] == [version]
    assert data["visible_error"] and data["messages"] == ["Ошибка ввода"]
    assert len(sent) == (1 if version == "WordPress" else 0)
    assert data["form_result"] == ("invalid" if sent else "no_submit")
    if field != "phone":
        assert data["suggestions"] == 0 and data["lookup_status"] == 200


def test_mts_next_banners_do_not_submit_form(page):
    from validation.registry import dismiss_overlays

    page.set_content("""<form onsubmit="window.sent=true;return false">
        <input data-testid=mts-address-street-input>
        <button data-testid=mts-city-selector-accept>Да</button></form>""")
    with pytest.raises(Incomplete):
        dismiss_overlays(page)
    assert not page.evaluate("window.sent")
    page.set_content("""<form><input data-testid=mts-address-street-input></form>
        <button data-testid=cookie-ok-button onclick="this.hidden=true">Принять</button>
        <button data-testid=mts-city-selector-accept onclick="this.hidden=true">Москва</button>""")
    dismiss_overlays(page)
    assert not page.locator("button:visible").count()
