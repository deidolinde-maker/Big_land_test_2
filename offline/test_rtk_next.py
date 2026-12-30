"""RTK Next in disconnected browser contexts. No requests reach the landing."""
import json

import allure
import pytest

from scenarios import rtk, rtk_next as nxt, thanks_phone as phones
from ui_checks import links
from validation.registry import registry_cases
from validation.address_flow import run_validation
from offline import test_beeline_ab as fixtures

FIELDS = """
<input data-testid=rtk-street-input>
<div data-testid=rtk-street-list><button type=button data-testid=rtk-suggestion>Улица</button></div>
<input data-testid=rtk-house-input>
<div data-testid=rtk-house-list><button type=button data-testid=rtk-suggestion>Дом</button></div>
<input data-testid=rtk-phone-input type=tel>
<button type=submit data-testid=rtk-submit>Подключить</button>
"""
HOME = """
<main data-testid=rtk-root>
<form data-testid=rtk-home-second-form>{0}</form>
<form data-testid=rtk-home-first-form>
<button data-testid=rtk-tab-flat type=button aria-pressed=true onclick="void 0">В квартиру</button>{0}
</form>
<button data-testid=rtk-connect-mobile>Подключить</button>
<article data-testid=rtk-card-11>
<button data-testid=rtk-tariff-connect onclick="document.querySelector('dialog').showModal()">Подключить</button>
</article>
<dialog data-testid=rtk-dialog-tariff><form data-testid=rtk-popup-tariff>{0}</form></dialog>
</main>
""".format(FIELDS) + """
<script>
for (const form of document.forms) form.onsubmit=async e=>{
  e.preventDefault();
  const d={attempt_id:'fixture',Phone:form.querySelector('input[type=tel]').value.slice(1),
           Place:'В квартиру',house_id:1};
  if(form.closest('dialog')) d.tariff_id=11;
  const res=await fetch('/api/orders',{method:'POST',body:JSON.stringify(d)});
  if(!res.ok)return;
  const data=await res.json();
  const phones={uuid:data.rtkUuid, original:'+'+d.Phone, primary:[],reserve:[]};
  sessionStorage.setItem('rtk-result',JSON.stringify({kind:'flat',phones}));
  history.pushState({}, '', '/tilda/form1/submitted');
  const markup=await (await fetch('/fixture/thanks')).text();
  document.open();
  document.write(markup);
  document.close();
}
</script>
"""
THANKS = """
<main data-testid=rtk-thanks>
<a href="/" data-testid=rtk-thanks-home>Домой</a>
<div data-testid=rtk-thanks-result>Результат</div>
<section data-testid=rtk-phones>
<div data-testid=rtk-phone-primary><input data-testid=rtk-phone-input readonly></div>
<div data-testid=rtk-phone-reserve>
<label data-testid=rtk-phone-label><input data-testid=rtk-phone-input readonly></label>
<button data-testid=rtk-phone-action>Изменить</button>
</div></section></main>
<script>
const info=JSON.parse(sessionStorage.getItem('rtk-result'));
const [main, reserve]=document.querySelectorAll('input');
main.value=info.phones.original;
const action=document.querySelector('button');
action.onclick=async()=>{
  if(reserve.readOnly){reserve.readOnly=false;action.innerText='Сохранить';return}
  const payload={uuid:info.phones.uuid,phone:reserve.value,type:'reserve'};
  if(window.mode==='swap')payload.type='primary';
  const send=()=>fetch('/api/orders/phone-change',{method:'POST',body:JSON.stringify(payload)});
  const reply=send();
  if(window.mode==='duplicate')send().catch(()=>{});
  const status=(await reply).status;
  if(status===503)setTimeout(()=>send().catch(()=>{}),150);
  if(status!==204)return;
  info.phones.reserve.push(reserve.value);
  sessionStorage.setItem('rtk-result',JSON.stringify(info));
  if(window.mode==='overwrite')main.value=reserve.value;
  reserve.readOnly=true;
  document.querySelector('label').dataset.saved='true';
}
</script>
"""


@pytest.fixture
def landing(browser, monkeypatch, tmp_path):
    monkeypatch.setenv("THANKS_RESERVE_DIR", str(tmp_path))
    monkeypatch.setattr(phones, "TIMEOUT", 1300)
    monkeypatch.setattr(rtk, "SUBMIT_CONFIRM_TIMEOUT_MS", 2000)
    monkeypatch.setattr(rtk, "send_step_alert", lambda *a, **k: None)
    monkeypatch.setattr(rtk, "log_error", lambda *a, **k: None)
    ctx = browser.new_context(service_workers="block", offline=True)
    page = ctx.new_page()
    sent, reports = [], []

    def record(body, *args, **kwargs):
        if kwargs.get("name") == "form-results":
            reports.append(json.loads(body))

    def route(r):
        q = r.request
        if q.url == nxt.ROOT + "fixture/thanks":
            return r.fulfill(content_type="text/html; charset=utf-8", body=THANKS)
        if q.resource_type == "document":
            html = THANKS if q.url == nxt.THANKS else HOME
            return r.fulfill(content_type="text/html; charset=utf-8", body=html)
        sent.append(q.url)
        if q.url == nxt.ORDER:
            return r.fulfill(json=dict(success=True, rtkUuid=f"local-id-{sent.count(nxt.ORDER)}", rtkFirst=True))
        if q.url == nxt.CHANGE:
            return r.fulfill(status=503 if getattr(page, "_simulate_503", False) else 204)
        return r.abort()

    monkeypatch.setattr(allure, "attach", record)
    ctx.route("**/*", route)
    yield page, sent, reports
    ctx.close()


@pytest.mark.parametrize("suffix", ["", "moskva"])
def test_sender_keeps_existing_form_count(landing, suffix):
    page, sent, reports = landing
    cfg = rtk.build_site_configs_from_brand_scope(scope="rtk")[nxt.ROOT+suffix]
    rtk.run_site_scenario(page, cfg)
    report, = reports
    assert report["status"] == "passed"
    assert [(e["form"], e["version"]) for e in report["attempts"]] == [
        ("checkaddress", "Next"), ("connection", "Next")]
    assert sent == [nxt.ORDER, nxt.CHANGE, nxt.ORDER, nxt.CHANGE]
    assert report["reserve_phone"] == dict(status="passed", step="readback", http=204, posts=1)
    assert [event["reserve_phone"]["posts"] for event in report["attempts"]] == [1, 1]
    assert all(x not in json.dumps(report) for x in ("local-id", phones.RESERVE_PHONE, rtk.PHONE_TEST_VALUE))


@pytest.mark.parametrize("mode,expected,count", [
    ("not_first", "not_first_application", 0), ("foreign", "unconfirmed_application", 0),
    ("prior", "reserve_history_mismatch", 0), ("unsent", "reserve_history_mismatch", 0),
    ("swap", "unexpected_update", 0), ("duplicate", "unexpected_update", 1),
    ("overwrite", "saved_pair_mismatch", 1), ("missing", "missing_rtk_receipt", 0),
    ("retry", "update_rejected", 1),
])
def test_reserve_bound_to_one_order(landing, mode, expected, count):
    page, sent, _ = landing
    page.goto(nxt.ROOT)
    nxt.detect(page)
    page._rtk_receipt = None if mode == "missing" else ("local-id", mode != "not_first")
    state = dict(uuid="another" if mode == "foreign" else "local-id",
                 original="+7"+rtk.PHONE_TEST_VALUE, primary=[], reserve=[])
    if mode == "prior":
        state["reserve"].append("+7"+phones.RESERVE_PHONE)
    if mode == "unsent":
        state["unsent"] = {"type": "reserve"}
    page.evaluate("p=>sessionStorage.setItem('rtk-result',JSON.stringify({kind:'flat',phones:p}))", state)
    page.goto(nxt.THANKS)
    page._simulate_503 = mode == "retry"
    page.evaluate("mode=>window.mode=mode", mode)
    result = phones.check(page, "rtk", rtk.PHONE_TEST_VALUE, 1)
    if mode == "retry":
        page.wait_for_timeout(350)
        assert result["http"] == 503
        assert phones.check(page, "rtk", rtk.PHONE_TEST_VALUE, 1)["reason"] == "previous_update_unconfirmed"
    assert result["status"] == ("skipped" if mode == "not_first" else "failed")
    assert result["reason"] == expected and sent == [nxt.CHANGE]*count


def test_wordpress_uses_original_selectors_and_mixed_session_stops(landing):
    page, sent, _ = landing
    page.goto(nxt.ROOT)
    page.set_content('<form class="wpcf7-form"></form>')
    nxt.detect(page)
    assert not nxt.active(page)
    page.set_content(HOME)
    with pytest.raises(RuntimeError, match="версия"):
        nxt.detect(page)
    assert not sent


def test_same_receipt_does_not_trigger_a_second_update(landing):
    page, sent, _ = landing
    page.goto(nxt.ROOT)
    nxt.detect(page)
    page._rtk_receipt = ("local-id", True)
    page.goto(nxt.THANKS)
    marker, _ = phones.claim("rtk", "local-id")
    marker.write_text('{"status":"passed"}', encoding="utf-8")
    assert phones.check(page, "rtk", rtk.PHONE_TEST_VALUE, 1)["reason"] == "application_already_checked"
    assert not sent


def test_missing_tariff_never_borrows_an_inline_form(landing):
    page, sent, _ = landing
    page.goto(nxt.ROOT)
    nxt.detect(page)
    entry, = nxt.cards(page)
    assert rtk.entries.wait_for_entry(rtk, page, entry, "connection", 150) == (None, None)
    assert not sent


def test_rtk_header_and_footer_ignore_support(landing):
    page, _, _ = landing
    contact = """<a data-testid=rtk-phone-support href="tel:123">Поддержка</a>
    <a data-testid=rtk-phone-connect href="tel:456"><small>Подключить интернет</small>
    <span data-testid=rtk-connect-number>456</span></a>"""
    html = f"<div data-testid=rtk-root><header>{contact}</header><footer>{contact}</footer></div>"
    raw = links.original(page, html, "rtk")
    assert raw["profile"] == "RTK Next"
    assert [(x["block"], x["text"]) for x in raw["links"]] == [("header", "456"), ("footer", "456")]


@pytest.mark.parametrize("field", ["street", "house", "phone"])
def test_registry_reuses_negative_cases(browser, monkeypatch, field):
    case = next(c for c in registry_cases("rtk") if c.field == field and c.url == nxt.ROOT)
    html = """<main data-testid=rtk-root><form data-testid=rtk-home-first-form>
    <button type=button data-testid=rtk-tab-flat onclick="void 0">В квартиру</button>
    <input data-testid=rtk-street-input><input data-testid=rtk-house-input>
    <input type=tel data-testid=rtk-phone-input>
    <button data-testid=rtk-submit type=submit>Отправить</button></form></main>"""
    monkeypatch.setattr(fixtures, "NEXT", html)
    script = fixtures.SCRIPT.replace("form.append(menu);", """
        const list=document.createElement('div');
        list.dataset.testid='rtk-'+key+'-list';
        menu.dataset.testid='rtk-suggestion';
        list.append(menu);
        form.append(list);""")
    sent, data = [], {}
    run_validation(fixtures.synthetic(browser, ["Next"], sent, script), case, 1, data, lambda _: None)
    assert data["actual_version"] == "RTK Next" and data["visible_error"]
    assert data["form_result"] == "no_submit" and not sent
