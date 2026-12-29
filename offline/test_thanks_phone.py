"""All requests, including initial navigation, are fulfilled inside the browser context."""
import importlib
import json

import pytest

from config.url_loader import build_site_configs_from_brand_scope
from scenarios import form_results, thanks_phone as phones

# Approved test pair. The fixture intercepts all browser requests.
PRIMARY = "1111111111"
OTHER = "9999999999"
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

    def setup(scope, mode="ok"):
        def route(r):
            if r.request.resource_type == "document":
                return r.fulfill(content_type="text/html", body=HTML)
            if r.request.method == "GET" and "/thanks-phone/state?" in r.request.url:
                return r.fulfill(status=503 if mode == "history_error" else 200, json={})
            if r.request.method != "POST":
                return r.abort()
            requests.append(r.request.url)
            if mode == "lost":
                return r.abort()
            state = dict(application_id=APP, original_phone="7"+PRIMARY,
                         events=[dict(kind="reserve", phone="7"+OTHER, event_id=EVENT)])
            if mode == "missing":
                state["events"] = []
            if mode == "foreign":
                state["application_id"] = "another"
            if mode == "changed":
                state["original_phone"] = OTHER
            return r.fulfill(status=503 if mode == "server" else 200, json={"state": state})

        ctx.route("**/*", route)
        page.goto("".join(phones.PILOT[scope]))
        page.evaluate(SETUP, dict(scope=scope, primary=PRIMARY, id=APP, mode=mode))
        return page, requests

    yield setup
    ctx.close()


@pytest.mark.parametrize("scope", list(phones.PILOT))
def test_one_update_for_each_brand(local, scope):
    page, requests = local(scope)
    result = phones.check(page, scope, PRIMARY, 50)
    assert result == dict(status="passed", step="readback", http=200, posts=1)
    assert phones.check(page, scope, PRIMARY, 50)["reason"] == "already_attempted_today"
    assert requests == [phones.PILOT[scope][0]+"wp-json/"+scope+"/v1/thanks-phone/accept"]


@pytest.mark.parametrize("scope", list(phones.PILOT))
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
    for scope, (root, _) in phones.PILOT.items():
        cases = build_site_configs_from_brand_scope(scope=scope)
        assert [url for url, cfg in cases.items() if phones.selected(scope, cfg)] == [root]
        assert not phones.selected(scope, {"base_url": root})
        assert not phones.selected(scope, {"base_url": root+"moskva", "_brand_scope": scope})


def test_no_false_recovery_after_a_timeout(local):
    page, requests = local("beeline", "lost")
    assert phones.check(page, "beeline", PRIMARY, 50)["status"] == "failed"
    retry = phones.check(page, "beeline", PRIMARY, 50)
    assert retry["status"] == "failed" and retry["reason"] == "daily_attempt_not_confirmed"
    assert len(requests) == 1


def test_concurrent_daily_claims_are_isolated_by_scope_and_environment(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setenv("THANKS_RESERVE_DIR", str(tmp_path))
    monkeypatch.setenv("TEST_ENV", "stage")
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(won for _, won in pool.map(phones.claim, ["rtk"] * 8)) == 1
    assert phones.claim("mts")[1]
    monkeypatch.setenv("TEST_ENV", "prod")
    assert phones.claim("rtk")[1]


@pytest.mark.parametrize("scope", list(phones.PILOT))
@pytest.mark.parametrize("mode", ["ok", "missing", "regional"])
def test_actual_brand_handler(local, scope, mode, monkeypatch):
    driver = importlib.import_module("scenarios."+scope)
    page, requests = local(scope, mode)
    url = phones.PILOT[scope][0]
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
