"""CL-035 is WordPress-only. Next still submits and records the main order."""
import importlib
import json
from types import SimpleNamespace

import pytest

from scenarios import form_results as results, thanks_phone as phones


@pytest.mark.parametrize("scope,root", [
    ("beeline", "https://online-beeline.ru/"),
    ("beeline", "https://beeline-internet.online/"),
    ("mts_gpon_ab", "https://mts-home-gpon.ru/"),
])
@pytest.mark.parametrize("mode", ["visible", "missing_body", "empty_mask", "absent"])
def test_next_only_submits_main_order(browser, tmp_path, monkeypatch, scope, root, mode):
    monkeypatch.setenv("THANKS_RESERVE_DIR", str(tmp_path))
    monkeypatch.delenv("THEME_DIR", raising=False)
    monkeypatch.setattr(phones, "HistoryWatch", lambda *args: pytest.fail("No WP history on Next"))
    monkeypatch.setattr(phones, "check", lambda *a, **kw: pytest.fail("No reserve step on Next"))
    driver = importlib.import_module("scenarios." + scope)
    posts, events = [], []
    html = """
        <section data-testid=mts-thanks-confirmation data-state=A>
        <div data-testid=mts-thanks-fields>
        <div data-testid=mts-thanks-user-phone>+7 (111) 111-11-11</div>
        <div data-testid=mts-thanks-reserve-phone>
        <input id=home-reserve data-testid=mts-thanks-reserve-phone-input>
        <button type=button data-testid=mts-thanks-reserve-phone-action>Сохранить</button>
        </div></div></section>
        <script>
          for(const event of ['input','click'])
            document.addEventListener(event, () => window.touched=true);
        </script>"""
    if mode == "empty_mask":
        html = html.replace("111) 111-11-11", "___) ___-__-__")
    if mode == "absent":
        html = "<main>Thanks</main>"

    def respond(route):
        req = route.request
        if req.method == "GET":
            return route.fulfill(content_type="text/html; charset=utf-8", body=html)
        posts.append(req.url)
        if req.url == root + "api/orders":
            if mode == "missing_body":
                return route.fulfill(status=201, body="")
            return route.fulfill(status=201, json={"success": True, "order_id": 12345})
        return route.abort()

    def execute(driver, run, cfg, effective_forms):
        run.begin("checkaddress", "inline")
        assert results.start_submit() == 1
        run.page.evaluate("""async () => {
            const reply=await fetch("/api/orders", {method:"POST", body:"fixture"});
            await reply.text();
        }""")
        run.page.goto(root + "thanks")
        results.submit_confirmed(driver.PHONE_TEST_VALUE)
        assert not run.pending
        events.extend(run.events)

    monkeypatch.setattr(results, "_execute", execute)
    with browser.new_context(offline=True, service_workers="block") as ctx:
        ctx._theme_session, ctx._theme_probes = "local", []
        ctx.route("**/*", respond)
        page = ctx.new_page()
        page.goto(root)
        page._beeline_next = scope == "beeline"
        page._use_mts_next_locators = scope == "mts_gpon_ab"
        page._gpon_signal = ("Next", "dom_next")
        results.run_brand_forms(driver, page, {"base_url": root, "_brand_scope": scope})
        assert not page.evaluate("window.touched")

    event, = events
    assert event["status"] == "confirmed"
    assert event["reserve_phone"] == {"status": "skipped", "reason": "next_reserve_not_supported"}
    assert event["order_response"]["posts"] == 1
    assert event["order_response"]["linked"] == (mode != "missing_body")
    assert posts == [root + "api/orders"]
    assert not list(tmp_path.rglob("*.json"))
    assert "12345" not in json.dumps(events)


@pytest.mark.parametrize("marker", ["_console_site_version", "_mts_console_site_version", "_mts_site_version"])
def test_console_signal_skips_before_any_phone_or_dom_access(marker):
    page = SimpleNamespace(**{marker: "Next"})
    assert phones.check(page, "mts", "", None) == {
        "status": "skipped", "reason": "next_reserve_not_supported"}
