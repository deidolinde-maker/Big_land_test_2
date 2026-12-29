"""Temporary phone references and exclusions are local to landing-ui."""
import json
from dataclasses import replace
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from config.brand_scope import available_brand_scopes, load_brand_scope_urls
from landing_checks.run import plan
from landing_checks.runtime import Incomplete
from ui_checks import links, reference
from ui_checks.config import TEMPORARY_LAYOUT_NUMBERS, phones
from validation.config import INVALID_PHONE

RT = "https://phone.example/"
EXCLUDED = {"https://mega-premium.ru/", "https://mega-premium.ru/moskva",
            "https://mega-premium.ru/sankt-peterburg"}


def test_only_internal_tracking_removed_from_phone_plan():
    registry = {url for scope in available_brand_scopes() for url in load_brand_scope_urls(scope)}
    planned = [c for scope, _, cases in plan("ui_checks", "phones") for c in cases]
    active = {c.url for c in planned if c.action == "number"}
    assert list(plan("ui_checks", "all")) == list(plan("ui_checks", "phones"))
    assert all(target.endswith("test_phone_links.py") for _, target, _ in plan("ui_checks", "all"))
    assert not list(plan("ui_checks", "connect"))
    assert EXCLUDED <= registry
    assert active == registry - EXCLUDED
    assert set(TEMPORARY_LAYOUT_NUMBERS) <= active
    assert {c.id for c in planned} == {c.id for c in phones()}
    assert sum(c.action == "region" for c in planned) == 1
    assert {c.url for c in phones("mega")} == set(load_brand_scope_urls("mega")) - EXCLUDED


@pytest.fixture
def temporary_reference(monkeypatch):
    monkeypatch.setitem(TEMPORARY_LAYOUT_NUMBERS, RT, ("4950194858", "4950194884"))
    return RT


def test_temporary_only_on_exact_url(temporary_reference):
    url = temporary_reference
    source = {"read_at": "local", "rules": []}
    data = {}
    assert reference.layout_numbers(source, url, "WordPress", data) == TEMPORARY_LAYOUT_NUMBERS[url]
    assert data["reference_source"] == "temporary_config" and data["rows"] == []
    for other in (url + "other", url.replace("https://", "https://moskva.")):
        with pytest.raises(Incomplete):
            reference.layout_numbers(source, other, "WordPress", {})
    with pytest.raises(Incomplete):
        reference.layout_numbers({"read_at": "local", "error": "Лист1 недоступен"}, url, "WordPress", {})


def sheet(monkeypatch, label, value=INVALID_PHONE, kind="Верстка", repeat=1):
    header = "id,Правило (ленд),Тип,Новый номер\n"
    csv = header + (f"1,{label},{kind},{value}\n" * repeat)
    response = SimpleNamespace(raise_for_status=lambda: None, content=csv.encode())
    monkeypatch.setattr(reference.requests, "get", lambda *args, **kwargs: response)
    return reference.snapshot([SimpleNamespace(url=RT)])


def test_sheet_replaces_temporary_without_merging(temporary_reference, monkeypatch):
    data = {}
    source = sheet(monkeypatch, urlsplit(RT).hostname)
    assert reference.layout_numbers(source, RT, "WordPress", data) == (INVALID_PHONE,)
    assert data["reference_source"] == "sheet" and data["row"] == 2


@pytest.mark.parametrize("options", [
    dict(label="phone.example", value=""),
    dict(label="phone.example", repeat=2),
    dict(label="phone.example - Б"),
    dict(label="Новая категория // phone.example"),
])
def test_new_unusable_sheet_rule_never_falls_back(temporary_reference, monkeypatch, options):
    source = sheet(monkeypatch, **options)
    with pytest.raises(Incomplete):
        reference.layout_numbers(source, RT, "WordPress", {})


def test_non_layout_rule_is_not_a_reference(temporary_reference, monkeypatch):
    source = sheet(monkeypatch, "phone.example", kind="Верстка колл не ответ")
    assert reference.layout_numbers(source, RT, "WordPress", {}) == TEMPORARY_LAYOUT_NUMBERS[RT]


def anchor(number, block="header", target=None):
    return f'<{block}><a class="PHONE" href="tel:{target or number}">{number}</a></{block}>'


@pytest.mark.parametrize("mode", ["first", "second", "wrong", "mixed", "href"])
def test_temporary_layout_and_tracking(temporary_reference, page, monkeypatch, mode):
    first, second = TEMPORARY_LAYOUT_NUMBERS[RT]
    html = {"first": anchor(first), "second": anchor(second), "wrong": anchor(INVALID_PHONE),
            "mixed": anchor(first) + anchor(second, "footer"), "href": anchor(first, target=second)}[mode]
    page.set_content(anchor(second if mode == "first" else first))
    reports = []
    monkeypatch.setattr(links, "TRACKING_WAIT_MS", 5)
    monkeypatch.setattr(links.allure, "attach", lambda text, *args: reports.append(text))
    case = replace(phones("rtk")[0], url=RT)
    data = {}
    args = page, SimpleNamespace(text=lambda: html), case, None, data, {"read_at": "local", "rules": []}
    if mode in ("first", "second"):
        links.check_links(*args)
        assert data["layout_status"] == "matched" and data["observed"][0]["tracking_confirmed"]
    else:
        with pytest.raises(AssertionError):
            links.check_links(*args)
        assert data["layout_status"] == "mismatch" and not data["observed"][0]["tracking_confirmed"]
    assert "Временный эталон из конфигурации" in reports[-1] and "совпадает с таблицей" not in reports[-1]
    for n in (first, second, INVALID_PHONE):
        assert n not in json.dumps(data) and n not in reports[-1]
