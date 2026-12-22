"""Reviewed URL and theme contract of the eight brand jobs."""
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit
import json

import pytest

from config.brand_scope import available_brand_scopes, load_brand_scope_urls
from config.url_loader import build_site_configs_from_brand_scope, _apply_desktop_inventory
from scenarios.mts_gpon_ab import effective_mts_gpon_expected_forms


def test_inventory_matches_jobs_without_duplicates():
    urls = [url for scope in available_brand_scopes() for url in load_brand_scope_urls(scope)]
    path = Path(__file__).resolve().parents[1] / "config/form_expectations/brand_desktop.json"
    pairs = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=list)
    keys = [key for key, _ in pairs]
    assert sorted(keys) == sorted(urls)
    assert len(set(keys)) == len(keys)
    assert all(len(items) == len(set(items)) for _, items in pairs)


@pytest.mark.parametrize("scope", available_brand_scopes())
def test_exact_desktop_forms_survive_sharding(scope):
    full = build_site_configs_from_brand_scope(scope=scope)
    split = {}
    for i in (1, 2):
        split.update(build_site_configs_from_brand_scope(scope=scope, url_shard_index=i, url_shard_total=2))
    assert full == split
    for url, cfg in full.items():
        host = urlsplit(url).hostname
        expected = {"checkaddress", "connection"}
        if scope == "providerdom" or host == "internet-mts-home.online":
            expected.add("profit")
        if host in {"mega-premium.ru", "mts-home-gpon.ru", "rtk-ru.online", "mega-home-internet.ru"}:
            expected.add("undecided")
        assert cfg["_expected_form_types"] == sorted(expected), url
        assert cfg["_expect_connection_cards"], url
        if scope == "mts_gpon_ab":
            assert effective_mts_gpon_expected_forms(
                SimpleNamespace(_use_mts_next_locators=True), expected
            ) == {"checkaddress", "connection"}
            assert effective_mts_gpon_expected_forms(
                SimpleNamespace(_use_mts_next_locators=False), expected
            ) == {"checkaddress", "connection", "undecided"}


def test_unreviewed_url_keeps_inherited_baseline():
    cfg = dict(base_url="https://rtk-ru.online/new", _expected_form_types=["moving"],
               _expect_connection_cards=False)
    original = dict(cfg)
    _apply_desktop_inventory({"new": cfg})
    assert cfg == original
