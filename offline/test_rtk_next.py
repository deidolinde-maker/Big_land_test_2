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
document.querySelector('button').onclick=()=>{
  window.changed=true;
  fetch('/api/orders/phone-change',{method:'POST'}).catch(()=>{});
};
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
    assert sent == [nxt.ORDER, nxt.ORDER]
    skipped = {"status": "skipped", "reason": "next_reserve_not_supported"}
    assert report["reserve_phone"] == skipped
    assert [event["reserve_phone"] for event in report["attempts"]] == [skipped, skipped]
    assert all(x not in json.dumps(report) for x in ("local-id", phones.RESERVE_PHONE, rtk.PHONE_TEST_VALUE))


def test_rtk_next_skips_even_with_visible_reserve(landing, tmp_path):
    page, sent, _ = landing
    page.goto(nxt.ROOT)
    nxt.detect(page)
    page.evaluate("""() => sessionStorage.setItem('rtk-result',
      JSON.stringify({kind:'flat',phones:{original:'+71111111111',reserve:[]}}))""")
    page.goto(nxt.THANKS)
    result = phones.check(page, "rtk", rtk.PHONE_TEST_VALUE, 1)
    assert result == {"status": "skipped", "reason": "next_reserve_not_supported"}
    assert not page.evaluate("window.changed")
    assert not page.get_by_test_id("rtk-phone-reserve").locator("input").input_value()
    assert not sent and not list(tmp_path.rglob("*.json"))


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
