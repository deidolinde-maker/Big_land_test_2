"""Variant attribution must work without access to either of the phone numbers."""
import json
from types import SimpleNamespace

import pytest

from landing_checks.runtime import Incomplete
from landing_checks.guard import Guard
from ui_checks import links
from ui_checks.config import phones
from ui_checks.reference import parse, reference
from ui_checks.variants import signals, variant_domain
from validation.config import PHONE, INVALID_PHONE


def directory(domain, traffic="разные источники", variants=("Б", "А")):
    rows = [["", f"Динамика // {traffic} // {domain} - {v}", "Верстка",
             PHONE if v == "А" else INVALID_PHONE] for v in variants]
    return {"read_at": "fixture", "rules": [vars(r) for r in parse(rows, {domain})]}


@pytest.mark.parametrize("domain,one,two", [
    ("beeline-internet.online", "WordPress", "Next"),
    ("mts-home-gpon.ru", "WordPress", "Next"),
    ("mts-home.online", "on", "off"),
    ("mts-home-online.ru", "wordpress_old", "wordpress_new"),
    ("mega-home-internet.ru", "A", "B"),
    ("dom-provider.online", "A", "B"),
])
def test_domain_binding(domain, one, two):
    traffic = "весь трафик" if domain == "mts-home-online.ru" else "разные источники"
    source = directory(domain, traffic)
    for value, expected, variant in [(one, PHONE, "А"), (two, INVALID_PHONE, "Б")]:
        data = {}
        assert reference(source, domain, "auto", data, signals={value}) == expected
        assert data["variant"] == variant
    for values in [set(), {one, two}, {"untrusted-value"}]:
        data = {}
        with pytest.raises(Incomplete):
            reference(source, domain, "auto", data, signals=values)
        assert "row" not in data and "untrusted-value" not in str(data)


def test_scope_and_qualifiers():
    domain = "mts-home.online"
    assert variant_domain("moskva." + domain) == domain
    assert variant_domain("other-" + domain) is None
    assert variant_domain(domain + ".invalid") is None
    assert reference(directory(domain), "moskva." + domain, "auto", {}, signals={"on"}) == PHONE
    for source in [directory(domain, "контекст"), directory(domain, variants=["А", "А"]),
                   directory(domain, variants=["Б", "В"])]:
        with pytest.raises(Incomplete):
            reference(source, domain, "auto", {}, signals={"on"})
    source = directory(domain)
    source["rules"][1]["geo"] = "тест"
    with pytest.raises(Incomplete):
        reference(source, domain, "auto", {}, signals={"on"})
    source["rules"].append(dict(source["rules"][0], domain="moskva." + domain))
    with pytest.raises(Incomplete):
        reference(source, "moskva." + domain, "auto", {}, signals={"off"})


def test_unlabelled_row_is_not_a_default_for_other_traffic():
    domain = "online-beeline.ru"
    source = directory(domain)
    source["rules"][1].update(variant="", traffic="")
    with pytest.raises(Incomplete):
        reference(source, domain, "WordPress", {})


@pytest.mark.parametrize("domain,markup,values", [
    ("mts-home.online", '<script>var mtsMonoTarif = {"variant":"off"};</script>', {"off"}),
    ("mts-home.online", '<script>var mtsMonoTarif = {"variant":"on"};</script>'
                        '<script>var mtsMonoTarif = {"variant":"off"};</script>', {"on", "off"}),
    ("mts-home.online", '<script>var mtsMonoTarif = window.someCode();</script>', {None}),
    ("mts-home-online.ru", r'<script>dataLayer.push({\"site_version\":\"wordpress_new\"});</script>',
     {"wordpress_new"}),
    ("mts-home-online.ru", '<p>site_version = "wordpress_old"</p>', set()),
    ("beeline-internet.online", '<script src="/_next/static/app.js"></script>', {"Next"}),
    ("mts-home-gpon.ru", '<form class=wpcf7-form></form>', {"WordPress"}),
    ("mts-home-gpon.ru", '<script src="/_next/main.js"></script><link href="/wp-content/style.css">',
     {"WordPress", "Next"}),
])
def test_inert_source(page, domain, markup, values):
    raw = links.original(page, markup, "auto")
    assert signals(page, "https://" + domain, domain, raw) == values


@pytest.mark.parametrize("domain,name", [("moskva.mega-home-internet.ru", "AB_variant_lovec"),
                                         ("dom-provider.online", "AB_telefon_all_page_variant")])
def test_only_the_matching_cookie(page, domain, name):
    url = f"https://{domain}/"
    page.context.add_cookies([dict(url=url, name=name, value="B"), dict(url=url, name=name + "__tracked", value="A"),
                              dict(url="https://other.invalid/", name=name, value="A")])
    assert signals(page, url, domain, {}) == {"B"}


@pytest.mark.parametrize("content", [
    'Подключить<span data-testid="mts-header-phone-number">{}</span>',
    '<span>Подключение</span><span>{}</span>',
    '{}<span>Для подключения</span>',
    '<span>Подключить интернет</span>{}',
])
def test_gpon_phone_excludes_label(page, content):
    markup = f'<header><a data-testid="mts-header-phone" href="tel:{PHONE}">{content.format(PHONE)}</a></header>'
    raw = links.original(page, markup, "mts_gpon_ab")
    assert raw["profile"] == "GPON Next"
    assert links.pair(raw["links"][0]) == (PHONE, PHONE)
    page.set_content(markup)
    assert page.locator("a").evaluate(links.READ)["text"] == PHONE


def test_slow_load_keeps_dom_evidence_and_marks_gap(page, monkeypatch):
    guard = Guard(page.context, "https://mts-home.online/")
    case = next(c for c in phones() if c.url == "https://mts-home.online/")
    monkeypatch.setattr(links, "TRACKING_WAIT_MS", 5)
    monkeypatch.setattr(links, "LOAD_TIMEOUT_MS", 5)
    page.context.route("**/*", lambda route: route.abort())
    markup = f'<header><a class=PHONE href="tel:{PHONE}">{PHONE}</a></header>'
    page.set_content(markup + '<script src="https://app.uiscom.ru/test.js"></script>')
    assert guard.uis_script_failed
    def delayed(*args, **kwargs):
        raise links.PlaywrightTimeout("simulated")
    monkeypatch.setattr(page, "wait_for_load_state", delayed)
    html = markup + '<script>var mtsMonoTarif = {"variant":"on"};</script>'
    data = {}
    with pytest.raises(Incomplete, match="load"):
        links.check_links(page, SimpleNamespace(text=lambda: html), case, guard, data, directory("mts-home.online"))
    assert data["uis_script_failed"] and not data["load_complete"]
    assert data["observed"][0]["consistent"]


def test_matching_other_variant_is_a_defect_even_if_tracker_repairs_it(page, monkeypatch):
    domain = "mts-home.online"
    case = next(c for c in phones() if c.url == "https://" + domain + "/")
    monkeypatch.setattr(links, "TRACKING_WAIT_MS", 5)
    markup = f'<header><a class=PHONE href="tel:{INVALID_PHONE}">{INVALID_PHONE}</a></header>'
    page.set_content(markup.replace(INVALID_PHONE, PHONE))
    html = markup + '<script>var mtsMonoTarif = {"variant":"on"};</script>'
    data = {}
    with pytest.raises(AssertionError):
        links.check_links(page, SimpleNamespace(text=lambda: html), case, None, data, directory(domain))
    assert data["variant"] == "А" and data["row"] == 2 and data["layout_rows"] == [1]
    assert not data["layout"][0]["text_matches"] and not data["layout"][0]["tel_matches"]
    assert data["observed"][0]["change"] == "changed"
    assert PHONE not in json.dumps(data) and INVALID_PHONE not in json.dumps(data)
