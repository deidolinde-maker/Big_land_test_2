"""All requests, including initial navigation, are fulfilled inside the browser context."""
import importlib
import json

import pytest

from config.url_loader import build_site_configs_from_brand_scope
from scenarios import form_results, thanks_phone as phones

# Approved test pair. The fixture intercepts all browser requests.
PRIMARY = "1111111111"
OTHER = "9999999999"
FIXTURES = {
    "rtk": ("https://rtk-ru.online/", "tilda/form1/submitted"),
    "beeline": ("https://beeline-ru.online/", "thanks"),
    "mts": ("https://mts-home.online/", "tilda/form1/submitted"),
}
APP = "application-local-test"
EVENT = "event-local-test"
HTML = """
<div hidden data-thanks-phone-history><input data-phone-input></div>
<div data-thanks-phone-history>
  <div data-phone-row="primary"><span data-phone-display></span></div>
  <div data-phone-row="reserve">
    <span data-phone-display>+7 (___) ___-__-__</span>
    <button data-phone-edit>Изменить</button>
    <input data-phone-input hidden>
    <button data-phone-save hidden>Сохранить</button>
  </div>
</div>
"""
SETUP = """({scope,primary,id,mode}) => {
    const seed = {phone:'7'+primary, ts:100, token:id, segment:'apartment'};
    if (mode==='stale') seed.ts=5;
    if (mode==='business') seed.segment='business';
    localStorage.setItem(scope+'_thanks_phone_seed_v1', JSON.stringify(seed));
    const context={linked:mode!=='unlinked', events:mode==='prior'?[{}]:[]};
    localStorage.setItem(scope+'_thanks_phone_history_v1', JSON.stringify({activeId:id,contexts:{[id]:context}}));
    const main=document.querySelector('[data-phone-row=primary] span');
    main.textContent='+7'+primary;
    const row=document.querySelector('[data-phone-row=reserve]');
    const input=row.querySelector('input'), display=row.querySelector('span');
    const edit=row.querySelector('[data-phone-edit]'), save=row.querySelector('[data-phone-save]');
    edit.onclick=()=>{input.hidden=save.hidden=false; display.hidden=edit.hidden=true};
    if (scope==='mts') edit.click();
    if (mode==='blur') input.onblur=()=>input.value='';
    if (mode==='existing') display.textContent='+7'+primary;
    window.earlyInput = false;
    input.addEventListener('input', () => { if (!window.historyReady) window.earlyInput = true; });
    const stateUrl = '/wp-json/'+scope+'/v1/thanks-phone/state?application_id=';
    const load = async application => {
        const reply = await fetch(stateUrl + encodeURIComponent(application));
        await reply.json();
        if (!reply.ok || application !== id) return;
        if (mode==='history_prior') {
            context.events.push({});
            localStorage.setItem(scope+'_thanks_phone_history_v1', JSON.stringify({activeId:id,contexts:{[id]:context}}));
        }
        window.historyReady = true;
    };
    save.onclick=async()=>{
        const phone=input.value.replace(/\\D/g,'');
        const data={application_id:id,event_id:'event-local-test',phone,kind:'reserve'};
        if (mode==='swap') data.kind='primary';
        if (mode==='other') data.application_id='other';
        const send=()=>fetch('/wp-json/'+scope+'/v1/thanks-phone/accept',
            {method:'POST',body:JSON.stringify(data),headers:{'Content-Type':'application/json'}});
        if (mode==='submit') fetch('/wp-json/contact-form-7/v1/contact-forms/1/feedback',
            {method:'POST'}).catch(()=>{});
        const result=send();
        if (mode==='duplicate') send().catch(()=>{});
        await result;
        if (mode==='overwrite') main.textContent=phone;
        input.hidden=save.hidden=true; display.hidden=false; display.textContent=phone;
    };
    if (mode==='history_absent') return;
    if (mode==='history_abort') return load(id).catch(() => {});
    if (mode==='history_stalled' || mode==='history_html') {
        load(id).catch(() => {});
        return;
    }
    if (mode==='history_foreign') return load('another');
    if (mode==='history_delayed' || mode==='history_prior') {
        setTimeout(() => load(id), 250);
        return;
    }
    return load(id);
}"""


@pytest.fixture
def local(browser, tmp_path, monkeypatch):
    monkeypatch.setenv("THANKS_RESERVE_DIR", str(tmp_path))
    monkeypatch.setattr(phones, "TIMEOUT", 1200)
    ctx = browser.new_context(service_workers="block", offline=True)
    page = ctx.new_page()
    requests = []

    def setup(scope, mode="ok", *, url=None, application=APP):
        def route(r):
            if r.request.resource_type == "document":
                return r.fulfill(content_type="text/html", body=HTML)
            if r.request.method == "GET" and "/thanks-phone/state?" in r.request.url:
                if mode == "history_abort":
                    return r.abort()
                if mode == "history_stalled":
                    return
                if mode == "history_html":
                    return r.fulfill(content_type="text/html", body="<html>proxy</html>")
                if mode == "history_wrong_body":
                    return r.fulfill(json={"state": {"application_id": "another"}})
                state = dict(application_id=application, original_phone="7"+PRIMARY, events=[])
                if mode == "history_wrong_primary":
                    state["original_phone"] = "7"+OTHER
                if mode == "history_server_prior":
                    state["events"].append({"kind": "reserve"})
                return r.fulfill(status=503 if mode == "history_error" else 200, json={"state": state})
            if r.request.method != "POST":
                return r.abort()
            requests.append(r.request.url)
            if mode == "lost":
                return r.abort()
            state = dict(application_id=application, original_phone="7"+PRIMARY,
                         events=[dict(kind="reserve", phone="7"+OTHER, event_id=EVENT)])
            if mode == "missing":
                state["events"] = []
            if mode == "foreign":
                state["application_id"] = "another"
            if mode == "changed":
                state["original_phone"] = OTHER
            return r.fulfill(status=503 if mode == "server" else 200, json={"state": state})

        ctx.route("**/*", route)
        page.goto(url or "".join(FIXTURES[scope]))
        page.evaluate(SETUP, dict(scope=scope, primary=PRIMARY, id=application, mode=mode))
        return page, requests

    yield setup
    ctx.close()


@pytest.mark.parametrize("scope", list(FIXTURES))
def test_one_update_for_each_brand(local, scope):
    page, requests = local(scope)
    result = phones.check(page, scope, PRIMARY, 50)
    assert result == dict(status="passed", step="readback", http=200, posts=1)
    assert phones.check(page, scope, PRIMARY, 50)["reason"] == "application_already_checked"
    assert requests == [FIXTURES[scope][0]+"wp-json/"+scope+"/v1/thanks-phone/accept"]


@pytest.mark.parametrize("scope", list(FIXTURES))
def test_waits_before_typing_when_history_is_late(local, scope):
    page, requests = local(scope, "history_delayed")
    result = phones.check(page, scope, PRIMARY, 50)
    assert result["status"] == "passed" and len(requests) == 1
    assert page.evaluate("window.historyReady && !window.earlyInput")


@pytest.mark.parametrize("mode,reason", [
    ("history_absent", "history_timeout"),
    ("history_foreign", "history_timeout"),
    ("history_error", "history_request_failed"),
    ("history_prior", "not_fresh_linked_application"),
])
def test_unconfirmed_or_changed_history_prevents_save(local, mode, reason):
    page, requests = local("rtk", mode)
    result = phones.check(page, "rtk", PRIMARY, 50)
    assert result == {"status": "failed", "step": "history", "reason": reason}
    assert not requests and not page.evaluate("window.earlyInput")
    assert page.locator("[data-phone-row=reserve] input").input_value() == ""


@pytest.mark.parametrize("mode,reason", [
    ("cleared", None),
    ("history_delayed", None),
    ("history_error", "history_request_failed"),
    ("history_abort", "history_request_failed"),
    ("history_stalled", "history_response_timeout"),
    ("history_html", "history_invalid_response"),
    ("history_wrong_body", "history_application_mismatch"),
    ("history_wrong_primary", "primary_changed"),
    ("history_server_prior", "not_fresh_linked_application"),
    ("history_foreign", "history_timeout"),
    ("history_absent", "history_timeout"),
    ("history_prior", "not_fresh_linked_application"),
])
def test_moscow_history_observed_from_submit(local, monkeypatch, mode, reason):
    """The first GET can finish and leave Resource Timing before the sender returns."""
    from scenarios import mts

    monkeypatch.setattr(phones, "HISTORY_RESPONSE_TIMEOUT", 700)
    url = "https://moskva.mts-home.online/"
    page, posts = local("mts", "history_absent", url=url)
    reads = []
    page.on("request", lambda r: reads.append(r) if "/thanks-phone/state?" in r.url else None)
    cfg = dict(base_url=url, _brand_scope="mts")
    observed = []

    def execute(driver, run, cfg, effective_forms):
        run.begin("checkaddress", "inline")
        assert form_results.start_submit() == 1
        local("mts", mode, url=url + "thanks")
        page.evaluate("""() => {
            const k = 'mts_thanks_phone_seed_v1';
            const seed = JSON.parse(localStorage.getItem(k));
            localStorage.setItem(k, JSON.stringify({...seed, ts:Date.now()}));
            performance.clearResourceTimings();
        }""")
        form_results.submit_confirmed(PRIMARY)
        observed.append(run.events[-1]["reserve_phone"])

    monkeypatch.setattr(form_results, "_execute", execute)
    form_results.run_brand_forms(mts, page, cfg)
    assert len(reads) == (0 if mode == "history_absent" else 1)
    assert not page.evaluate("window.earlyInput")
    if reason:
        assert observed == [dict(status="failed", step="history", reason=reason)]
        assert not posts
        assert not page.locator("[data-phone-row=reserve] input").input_value()
    else:
        assert observed == [dict(status="passed", step="readback", http=200, posts=1)]
        assert posts == [url + "wp-json/mts/v1/thanks-phone/accept"]


@pytest.mark.parametrize("mode,count", [
    ("stale", 0), ("business", 0), ("blur", 0), ("existing", 0), ("unlinked", 0), ("prior", 0),
    ("swap", 0), ("other", 0), ("duplicate", 1), ("submit", 1),
    ("lost", 1), ("server", 1), ("foreign", 1), ("missing", 1), ("changed", 1), ("overwrite", 1),
])
def test_no_second_submit_or_sensitive_diagnostics(local, mode, count):
    page, requests = local("rtk", mode)
    result = phones.check(page, "rtk", PRIMARY, 50)
    assert result["status"] == "failed"
    assert len(requests) == count
    assert all(url.endswith("/thanks-phone/accept") for url in requests)
    assert not any(s in json.dumps(result) for s in (APP, EVENT, PRIMARY, OTHER))


@pytest.mark.parametrize("value", ["", "short", "+7"+PRIMARY])
def test_reject_invalid_or_duplicate_number(value, monkeypatch):
    monkeypatch.setattr(phones, "RESERVE_PHONE", value)
    assert phones.check(None, "mts", PRIMARY, 50)["reason"] == "invalid_test_phones"


def test_exact_registry():
    selected = []
    from config.brand_scope import available_brand_scopes
    for scope in available_brand_scopes():
        cases = build_site_configs_from_brand_scope(scope=scope)
        for url, cfg in cases.items():
            assert phones.selected(scope, cfg) == (scope in phones.BRANDS)
            if phones.selected(scope, cfg):
                selected.append(url)
            assert not phones.selected(scope, {"base_url": url})
        assert not phones.selected(scope, {"base_url": "https://example.invalid/", "_brand_scope": scope})
    assert len(set(selected)) == len(selected) == 24


def test_no_false_recovery_after_a_timeout(local):
    page, requests = local("beeline", "lost")
    assert phones.check(page, "beeline", PRIMARY, 50)["status"] == "failed"
    retry = phones.check(page, "beeline", PRIMARY, 50)
    assert retry["status"] == "failed" and retry["reason"] == "previous_update_unconfirmed"
    assert len(requests) == 1


def test_concurrent_claims_are_isolated_by_application_brand_and_environment(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setenv("THANKS_RESERVE_DIR", str(tmp_path))
    monkeypatch.setenv("TEST_ENV", "stage")
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(won for _, won in pool.map(lambda scope: phones.claim(scope, APP), ["rtk"] * 8)) == 1
    assert phones.claim("mts", APP)[1]
    assert not phones.claim("mts_gpon_ab", APP)[1]
    assert phones.claim("rtk", APP + "-second")[1]
    assert APP not in str(list(tmp_path.rglob("*")))
    monkeypatch.setenv("TEST_ENV", "prod")
    assert phones.claim("rtk", APP)[1]


@pytest.mark.parametrize("scope", list(FIXTURES))
@pytest.mark.parametrize("mode", ["ok", "missing", "regional"])
def test_actual_brand_handler(local, scope, mode, monkeypatch):
    driver = importlib.import_module("scenarios."+scope)
    page, requests = local(scope, mode)
    url = FIXTURES[scope][0]
    if mode == "regional":
        url += "moskva"
    cfg = dict(base_url=url, _brand_scope=scope, _source_mode="url_file",
               _expected_form_types=["checkaddress"])
    run = form_results.FormResults(driver, page, cfg)
    steps = []
    monkeypatch.setattr(driver.entries, "inline_address_form", lambda p: p.locator("[data-phone-row=primary]"))
    monkeypatch.setattr(driver, "fill_form", lambda *a: True)
    monkeypatch.setattr(driver, "find_submit", lambda *a: page.locator("[data-phone-row=primary]"))
    monkeypatch.setattr(driver, "safe_goto", lambda *a: (True, None, None))
    monkeypatch.setattr(driver, "close_overlays", lambda *a: None)
    assert driver.PHONE_TEST_VALUE == PRIMARY and phones.RESERVE_PHONE == OTHER

    def submit(*args, **kwargs):
        steps.append(("submit", kwargs["attempts"]))
        page.evaluate("""scope => {
            const key=scope+'_thanks_phone_seed_v1';
            const s=JSON.parse(localStorage.getItem(key)); s.ts=Date.now();
            localStorage.setItem(key,JSON.stringify(s));
        }""", scope)
        return True

    def back(*args, **kwargs):
        steps.append(("back", len(requests)))
        return True, ""

    monkeypatch.setattr(driver, "submit_with_confirmation", submit)
    monkeypatch.setattr(driver, "verify_thanks_close_and_return", back)
    token = form_results._current.set(run)
    try:
        run.begin("checkaddress", "inline")
        run.outcome(*driver.process_checkaddress_form(page, url))
    finally:
        form_results._current.reset(token)
    assert steps == [("submit", 2 if mode == "regional" else 1), ("back", int(mode != "regional"))]
    assert run.confirmed == {"checkaddress"}
    assert bool(run.pending) == (mode == "missing")
    if mode == "regional":
        assert "reserve_phone" not in run.info
    else:
        assert run.info["reserve_phone"]["status"] == {"ok": "passed", "missing": "failed"}[mode]


@pytest.mark.parametrize("scope,url", [
    (scope, url) for scope in phones.BRANDS for url in build_site_configs_from_brand_scope(scope=scope)
])
def test_wp_contract_on_each_registered_origin(local, scope, url):
    from urllib.parse import urlsplit

    brand = phones.BRANDS[scope]
    root = "https://" + urlsplit(url).netloc + "/"
    path = "tilda/form1/submitted" if urlsplit(url).hostname in (
        "rtk-home.ru", "rtk-ru.online", "beeline-internet.online", "mts-home.online",
        "mts-home-gpon.ru", "mts-home-online.ru") else "thanks"
    page, requests = local(brand, url=root + path + "?source=fixture")
    result = phones.check(page, scope, PRIMARY, 50, url=url)
    assert result["status"] == "passed"
    assert requests == [root + "wp-json/" + brand + "/v1/thanks-phone/accept"]


@pytest.mark.parametrize("scope,segment", [("rtk", "private_house"), ("beeline", "private_house"),
                                           ("mts_gpon_ab", "house")])
def test_private_house_is_bound_to_the_chosen_service(local, scope, segment):
    brand = phones.BRANDS[scope]
    url = next(iter(build_site_configs_from_brand_scope(scope=scope)))
    page, requests = local(brand, url=url + "thanks")
    page.evaluate("""([brand, segment]) => {
        const key = brand + '_thanks_phone_seed_v1'
        const seed = JSON.parse(localStorage.getItem(key))
        localStorage.setItem(key, JSON.stringify({...seed, segment}))
    }""", [brand, segment])
    assert phones.check(page, scope, PRIMARY, 50, url=url, service="В квартиру")["status"] == "failed"
    assert not requests
    assert phones.check(page, scope, PRIMARY, 50, url=url, service="В частный дом")["status"] == "passed"
    assert len(requests) == 1


@pytest.mark.parametrize("service,places,reason", [
    ("В частный дом", [["В частный дом"]], None),
    ("В квартиру", [["В квартиру"]], None),
    ("В частный дом", [["В квартиру"]], "different_service"),
    ("В квартиру", [["В частный дом"]], "different_service"),
    ("В частный дом", [], "unconfirmed_place"),
    ("В частный дом", [[]], "unconfirmed_place"),
    ("В частный дом", [["В частный дом", "В квартиру"]], "unconfirmed_place"),
    ("В частный дом", [["В частный дом"], ["В частный дом"]], "unconfirmed_place"),
])
def test_mts_place_is_taken_from_this_submit_not_apartment_seed(local, service, places, reason):
    from scenarios import mts

    page, requests = local("mts")
    url = FIXTURES["mts"][0]
    run = form_results.FormResults(mts, page, {"base_url": url, "_brand_scope": "mts"})
    token = form_results._current.set(run)
    try:
        run.begin("connection", "connection_card#1", service)
        assert form_results.start_submit() == 1
        with mts.capture_mts_places(page, service) as posts:
            page.evaluate("""async submissions => {
                for (const places of submissions) {
                    const data = new FormData();
                    data.append('_wpcf7', 'fixture');
                    for (const place of places) data.append('Place', place);
                    await fetch('/wp-admin/admin-ajax.php', {method:'POST', body:data});
                }
                const key = 'mts_thanks_phone_seed_v1';
                const seed = JSON.parse(localStorage.getItem(key));
                localStorage.setItem(key, JSON.stringify({...seed, ts:Date.now()}));
            }""", places)
        assert posts == places
        form_results.submit_confirmed(PRIMARY, mts_places=posts)
    finally:
        form_results._current.reset(token)
    result = run.events[-1]["reserve_phone"]
    updates = [url for url in requests if url.endswith("/thanks-phone/accept")]
    if reason:
        assert result == {"status": "failed", "step": "application", "reason": reason}
        assert run.pending and not updates
    else:
        assert result["status"] == "passed" and len(updates) == 1 and not run.pending


def test_each_home_application_has_its_own_result_and_failure_survives(local):
    from scenarios import rtk

    url = FIXTURES["rtk"][0]
    page, requests = local("rtk")
    run = form_results.FormResults(rtk, page, {"base_url": url, "_brand_scope": "rtk"})
    token = form_results._current.set(run)
    try:
        for i, form in enumerate(("checkaddress", "connection", "undecided", "profit")):
            run.begin(form, "fixture")
            assert form_results.start_submit() == 1
            local("rtk", "server" if i == 0 else "ok", application=APP + str(i))
            page.evaluate("""() => {
                const key='rtk_thanks_phone_seed_v1'
                const seed=JSON.parse(localStorage.getItem(key))
                localStorage.setItem(key,JSON.stringify({...seed,ts:Date.now()}))
            }""")
            form_results.submit_confirmed(PRIMARY)
        assert [a["reserve_phone"]["status"] for a in run.events] == ["failed", "passed", "passed", "passed"]
        assert len(requests) == 4 and run.pending and run.info["reserve_phone"]["status"] == "failed"
        for form, service in [("business", None), ("connection", "Мобильная связь")]:
            run.begin(form, "fixture", service)
            assert form_results.start_submit() == 2
            form_results.submit_confirmed(PRIMARY)
            assert "reserve_phone" not in run.events[-1]
        assert len(requests) == 4
    finally:
        form_results._current.reset(token)


def test_absent_reserve_never_causes_resubmission(local, monkeypatch):
    page, requests = local("beeline", url="https://beeline-ru.pro/thanks")
    page.set_content("<main>Спасибо</main>")
    monkeypatch.setattr(phones, "TIMEOUT", 120)
    result = phones.check(page, "beeline", PRIMARY, 50, url="https://beeline-ru.pro/")
    assert result == {"status": "skipped", "reason": "reserve_not_available"}
    assert phones.check(page, "beeline", PRIMARY, 50, url=FIXTURES["beeline"][0])["status"] == "failed"
    assert not requests
