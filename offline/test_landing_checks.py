"""Synthetic documents and loopback server only; do not use remote sites."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread
from types import SimpleNamespace

import pytest
from playwright.sync_api import Error

from landing_checks.guard import Guard
from landing_checks.notify import message
from landing_checks.run import coverage
from landing_checks.runtime import Incomplete
from ui_checks.config import phones, WP, REGIONAL
from ui_checks.links import check_links, compare
from ui_checks.reference import normalize, parse, reference
from validation.config import pilot_cases as cases, PHONE, INVALID_PHONE
from validation.flow import validate


@pytest.fixture(scope="module")
def server():
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            received.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<main>local</main>")

        def do_POST(self):
            received.append("POST")
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args):
            pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=http.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{http.server_port}/", received
    http.shutdown()
    thread.join()
    http.server_close()


@pytest.fixture
def local(browser, server):
    url, received = server
    received.clear()
    context = browser.new_context(service_workers="block")
    guard = Guard(context, url)
    page = context.new_page()
    page.set_default_timeout(1500)
    page.goto(url)
    yield page, guard, received
    context.close()


FORM = """<header><span id=city>Москва</span></header>
<form class=wpcf7-form action="/wp-json/contact-form-7/v1/contact-forms/1/feedback"
 method="post" novalidate>
<input type=hidden name=_wpcf7 value=1>
<span class=wpcf7-form-control-wrap><input aria-required=true id=street class=checkaddress_address_street>
<span hidden class=wpcf7-not-valid-tip>!</span></span>
<div id=street-list hidden><button type=button class=autocomplete-item>Рязанский пр-кт, Москва</button></div>
<input type=hidden name=IStreet>
<input aria-required=true readonly id=house class=checkaddress_address_house>
<div id=house-list hidden><button type=button class=autocomplete-item>83/2 к 2</button></div>
<input type=hidden name=IHouse>
<style>input[aria-invalid=true]{border:2px solid red}</style>
<span class=wpcf7-form-control-wrap><input aria-required=true type=tel class=checkaddress_address_phone>
<span hidden role=alert>Ошибка телефона</span></span>
<button type=submit class=checkaddress_address_button_send>Проверить адрес</button></form>
<script>
const f = document.forms[0], s = f.querySelector('#street'), h = f.querySelector('#house');
const sl = document.querySelector('#street-list'), hl = document.querySelector('#house-list');
s.oninput = () => {
    sl.hidden = !s.value;
    h.value = f.IHouse.value = f.IStreet.value = '';
    h.readOnly = true;
};
sl.firstChild.onclick = () => { f.IStreet.value = '10'; h.readOnly = false; sl.hidden = true; };
h.oninput = () => hl.hidden = !h.value;
hl.firstChild.onclick = () => { f.IHouse.value = '20'; hl.hidden = true; };
const p = f.querySelector('input[type=tel]');
f.onsubmit = e => {
    const bad = !f.IStreet.value ? s : !f.IHouse.value ? h : p.value !== 'VALID_PHONE' ? p : null;
    if (bad) {
        e.preventDefault();
        bad.setAttribute('aria-invalid','true');
        if (bad === p) p.nextElementSibling.hidden = false;
        if (bad === s) document.querySelector('.wpcf7-not-valid-tip').hidden = false;
    }
};
</script>""".replace("VALID_PHONE", PHONE)
ALL = [c for group in ("phone", "required_fields", "address") for c in cases(group)]


@pytest.mark.parametrize("case", ALL, ids=lambda c: c.id)
def test_validation(local, case):
    page, guard, received = local
    page.set_content(FORM)
    data = {}
    validate(page, guard, case, data)
    assert not guard.events and "POST" not in received
    assert data["field_state"]["invalid"]


@pytest.mark.parametrize("handler,transport", [
    ("null", "document"),
    ("e => {e.preventDefault(); fetch(f.action, {method:'POST'}).catch(()=>{});}", "fetch"),
    ("e => {e.preventDefault(); let x=new XMLHttpRequest();x.open('POST','/unknown');x.send()}", "xhr"),
])
def test_broken_validation_is_a_defect(local, handler, transport):
    page, guard, received = local
    page.set_content(FORM + f"<script>f.onsubmit = {handler}</script>")
    try:
        with pytest.raises((AssertionError, Error)):
            validate(page, guard, cases("phone")[2], {})
    finally:
        page.wait_for_timeout(200)
    assert guard.events == [{"method": "POST", "transport": transport}]
    assert guard.attempt_details[0]["kind"] == ("unknown" if transport == "xhr" else "cf7_feedback")
    assert "POST" not in received


def test_initial_collect_is_blocked_and_detected_during_input(local):
    page, guard, received = local
    for interacting in (False, True):
        guard.interacting = interacting
        assert not page.evaluate("""fetch('/wp-json/secret-landing-access/v2/collect',
            {method:'POST'}).then(()=>true,()=>false)""")
        assert len(guard.events) == int(interacting)
    assert guard.blocked_collect == 1 and guard.blocked_writes == 2
    assert "POST" not in received


def test_cf7_schema_is_not_a_submission(local):
    page, guard, received = local
    guard.interacting = True
    endpoint = "/wp-json/contact-form-7/v1/contact-forms/17/feedback"
    schema = endpoint + "/schema"
    assert page.evaluate("url => fetch(url).then(r => r.ok)", schema)
    assert schema in received
    assert guard.cf7_schemas == {"17"}
    guard.verify()
    for url, method in [(schema, "POST"), (endpoint, "GET"), (schema + "/orders", "GET"),
                        (schema + "?action=submit", "GET")]:
        assert not page.evaluate("([url,method]) => fetch(url,{method}).then(()=>true,()=>false)", [url, method])
    assert [event["method"] for event in guard.events] == ["POST", "GET", "GET", "GET"]
    assert "POST" not in received and endpoint not in received


def test_suggestions_allowed_and_creation_denied(local):
    page, guard, received = local
    guard.interacting = True
    for path in ("/wp-json/cf7proxy/v1/streets", "/wp-json/landings-address/v1/houses",
                 "/wp-admin/admin-ajax.php?action=cf7_proxy_houses"):
        assert page.evaluate("url => fetch(url).then(r => r.ok)", path)
        assert path in received
    page.evaluate("fetch('/orders').catch(()=>false)")
    assert "/orders" not in received
    with pytest.raises(AssertionError):
        guard.verify()


def test_pilot_address_option_and_retained_street_id(local):
    page, guard, received = local
    html = FORM.replace("Рязанский пр-кт, Москва", "пр-кт Рязанский<br>г Москва")
    page.set_content(html.replace("f.IHouse.value = f.IStreet.value =", "f.IHouse.value ="))
    data = {}
    with pytest.raises(AssertionError):
        validate(page, guard, cases("address")[-1], data)
    assert data["stage"] == "address-reset"
    assert data["address_state"]["old_street_retained"]
    assert data["address_state"]["house_id_clear"]
    assert "POST" not in received and not guard.events


def test_stale_house_id_and_unknown_form(local):
    page, guard, _ = local
    page.set_content(FORM.replace('h.value = f.IHouse.value =', 'h.value ='))
    with pytest.raises(AssertionError):
        validate(page, guard, cases("address")[-1], {})
    page.set_content(FORM.replace("wpcf7-form ", "unknown "))
    with pytest.raises(Incomplete):
        validate(page, guard, cases("phone")[0], {})
    assert not guard.events


@pytest.mark.parametrize("value", [PHONE, "7" + PHONE, "8" + PHONE, int(PHONE), float(PHONE), "+7 (999) 999-99-99"],
                         ids=["local", "country", "trunk", "integer", "float", "formatted"])
def test_normalization(value):
    assert normalize(value) == PHONE


@pytest.mark.parametrize("value", ["", "1" + PHONE, PHONE[:-1], PHONE + "#", "7" + PHONE + "0"],
                         ids=["empty", "prefix", "short", "suffix", "long"])
def test_invalid_digits(value):
    with pytest.raises(ValueError):
        normalize(value)


def sheet(rows):
    return {"read_at": "local", "rules": [vars(r) for r in parse(rows, {"beeline-ru.online"})]}


def test_exact_reference_only():
    rows = [["", "beeline-ru.online", kind, PHONE] for kind in
            ("Резервный", "Статический", "Динамический", "Верстка колл не ответ")]
    rows += [["", "outside.invalid", "Верстка", PHONE],
             ["", "beeline-ru.online (тестовый)", "Верстка", PHONE],
             ["", "Динамика // Разные источники // beeline-ru.online - А", "Верстка", PHONE],
             ["", "Динамика // Разные источники // beeline-ru.online - Б", "Верстка", INVALID_PHONE]]
    source = sheet(rows)
    assert len(source["rules"]) == 3
    with pytest.raises(Incomplete):
        reference(source, "beeline-ru.online", "Next", {})
    assert reference(source, "beeline-ru.online", "Next", {},
                     {("beeline-ru.online", "Next"): ("А", "разные источники", "")}) == PHONE
    row = ["", "beeline-ru.online", "Верстка", PHONE]
    with pytest.raises(Incomplete):
        reference(sheet([row, row]), "beeline-ru.online", "Next", {})


def test_separate_comparison():
    result = compare({"text": PHONE, "href": "tel:" + INVALID_PHONE, "block": "header"}, PHONE)
    assert result["text_matches"] and not result["tel_matches"] and not result["consistent"]


def markup(value):
    return f'<header><span id=city>Москва</span><a class=PHONE href="tel:{value}">{value}</a></header>'


@pytest.mark.parametrize("wrong,missing", [(True, False), (False, True), (False, False)])
def test_tracking_is_independent(local, wrong, missing):
    page, guard, _ = local
    raw = markup(INVALID_PHONE if wrong else PHONE)
    page.set_content(raw + "<script>document.querySelector('a').outerHTML = " +
                     json.dumps(f'<a class="PHONE" href="tel:{INVALID_PHONE}">{INVALID_PHONE}</a>') + "</script>")
    source = sheet([] if missing else [["", "beeline-ru.online", "Верстка", PHONE]])
    data = {}
    case = next(c for c in phones("beeline") if c.url == WP)
    args = page, SimpleNamespace(text=lambda: raw), case, guard, data, source
    if missing or wrong:
        with pytest.raises(Incomplete if missing else AssertionError):
            check_links(*args)
    else:
        check_links(*args)
    assert data["observed"][0]["consistent"]
    if wrong:
        assert not data["layout"][0]["text_matches"] and not data["layout"][0]["tel_matches"]
    assert PHONE not in json.dumps(data) and INVALID_PHONE not in json.dumps(data)


@pytest.mark.parametrize("city", ["Санкт-Петербург", "Вы находитесь в Санкт-Петербурге"])
def test_changed_region_reads_new_dom(browser, city):
    context = browser.new_context(service_workers="block")
    html = markup(PHONE) + f'<a href="{REGIONAL}" class="city-coverage__link">Санкт-Петербург</a>'
    changed = markup(INVALID_PHONE).replace("Москва", city).replace("tel:" + INVALID_PHONE, "tel:" + PHONE)
    context.route("**/*", lambda r: r.fulfill(body=html if r.request.url == WP else changed,
                                             content_type="text/html; charset=utf-8"))
    page = context.new_page()
    try:
        response = page.goto(WP)
        data = {}
        with pytest.raises(AssertionError):
            check_links(page, response, phones("beeline")[-1], SimpleNamespace(documents=set()), data, {})
        assert data["before"][0]["consistent"] and not data["after"][0]["consistent"]
        assert data["region_after"] == "Санкт-Петербург"
    finally:
        context.close()


def test_coverage_and_recovery(tmp_path, monkeypatch):
    xml = tmp_path / "result.xml"
    xml.write_text('<testsuite><testcase name="test_one[x-chromium]"/></testsuite>')
    assert coverage(xml, ["x"])
    assert not coverage(xml, ["x", "y"])
    xml.write_text('<testsuite><testcase name="test_one[x-chromium]"><skipped/></testcase></testsuite>')
    assert not coverage(xml, ["x"])
    # Recovery requires a real, complete result for the expected case.
    monkeypatch.setattr("landing_checks.run.plan", lambda *_: [("local", "", [SimpleNamespace(id="x")])])
    folder = tmp_path / "local" / "allure"
    folder.mkdir(parents=True)
    (folder / "x-result.json").write_text(json.dumps({
        "status": "passed", "parameters": [{"name": "case_id", "value": "'x'"}]}))
    for suite, group in (("validation", "registry"), ("ui_checks", "phones")):
        env = dict(JOB_NAME="local", BUILD_URL="local", BUILD_NUMBER="1", CHECK_SUITE=suite,
                   CHECK_GROUP=group, CHECK_RESULT="SUCCESS", LAST_FAILED="true", REPORT_ROOT=str(tmp_path))
        assert "Восстановлено" in message(env)
        assert "Восстановлено" not in message(dict(env, CHECK_RESULT="FAILURE"))
        assert "Восстановлено" not in message(dict(env, LAST_FAILED="false"))
        assert "Восстановлено" not in message(dict(env, CHECK_GROUP="beeline-ab"))
        assert "Восстановлено" not in message(dict(env, CHECK_GROUP="all"))


def test_child_reports_blocked_request_without_private_data(tmp_path, server):
    import os
    from pathlib import Path
    import subprocess
    import sys

    url, received = server
    received.clear()
    probe = tmp_path / "test_probe.py"
    probe.write_text(
        "from dataclasses import replace\n"
        "from landing_checks.runtime import run_case, apply_blocking_profile, collect\n"
        "from validation.config import pilot_cases as cases\n"
        "from validation.flow import validate\n"
        f"case = replace(cases('phone')[2], url={url!r})\n"
        "def pytest_generate_tests(metafunc): collect(metafunc, [case])\n"
        "def test_probe(case_id, run_case):\n"
        "    def check(page, response, guard, data):\n"
        f"        page.set_content({FORM!r})\n"
        "        page.evaluate(\"() => {f.onsubmit=e=>{e.preventDefault();fetch(f.action,{method:'POST'}).catch(()=>{})}}\")\n"
        "        validate(page, guard, case, data)\n"
        "    run_case(case, check)\n", encoding="utf-8")
    root = Path(__file__).resolve().parents[1]
    (tmp_path / "conftest.py").write_bytes((root / "conftest.py").read_bytes())
    xml = tmp_path / "result.xml"
    output = tmp_path / "allure"
    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(probe), "--confcutdir", str(tmp_path),
         "--browser=chromium", "--brand-scope=beeline", "--junitxml", str(xml),
         "--alluredir", str(output), "-q", "-p", "no:cacheprovider"],
        env=dict(os.environ, LANDING_ENV="local", BROWSER_PROXY="", PW_VIDEO_DIR=str(tmp_path / "video")),
        cwd=root,
        capture_output=True, timeout=45)
    assert result.returncode == 1, result.stdout
    assert coverage(xml, [cases("phone")[2].id])
    report, = output.glob("*-result.json")
    result_data = json.loads(report.read_text(encoding="utf-8"))
    assert result_data["status"] == "failed"
    files = {item["name"]: output / item["source"] for item in result_data["attachments"]}
    assert "Форма после действия" in files
    evidence = json.loads(files["result"].read_text(encoding="utf-8"))
    assert evidence["actual"] == "behavior" and evidence["attempted_post"]
    assert "POST" not in received
    for path in [xml, *output.glob("*.json")]:
        content = path.read_text(encoding="utf-8")
        assert PHONE not in content and INVALID_PHONE not in content
