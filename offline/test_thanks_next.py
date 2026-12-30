"""Next home Thanks, fully intercepted. Never navigate to a public server."""
import importlib
import json

import pytest

from scenarios import form_results as results, thanks_phone as phones

PRIMARY = "1111111111"
RESERVE = "9999999999"
BEE = "https://online-beeline.ru/"
GPON = "https://mts-home-gpon.ru/"
BEE_HTML = """
<input id=business-thanks-reserve type=tel>
<input id=home-primary readonly value="+71111111111">
<div><input id=home-reserve><button type=button>сохранить</button></div>
<script>
const extra=document.querySelector("#home-reserve");
document.querySelector("button").onclick=async()=>{
  const stored=JSON.parse(sessionStorage.getItem("beeline-phones:v1"));
  const payload={uuid:stored.uuid,phone:extra.value,type:"reserve"};
  if(window.swap) payload.type="primary";
  const reply=await fetch("/api/orders/phone-change",{method:"POST",
    headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
  if(reply.status!==204)return;
  stored.reserve.push(extra.value);
  sessionStorage.setItem("beeline-phones:v1",JSON.stringify(stored));
  extra.readOnly=true;
}
</script>"""
MTS_HTML = """
<section data-testid=mts-thanks-confirmation data-state=A>
<div data-testid=mts-thanks-fields>
<div data-testid=mts-thanks-user-phone>Ваш номер +7 111 111 11 11</div>
<div data-testid=mts-thanks-reserve-phone>Резервный номер +7 (___) ___-__-__
<button type=button data-testid=mts-thanks-reserve-phone-action>Изменить</button></div>
</div>
<button onclick="window.submitted=true">Отправить</button>
</section>
<script>
const section=document.querySelector("section");
const action=document.querySelector("button");
action.onclick=()=>{
 const el=section.querySelector("input");
 if (!el) {
   action.insertAdjacentHTML("beforebegin", "<input data-testid=mts-thanks-reserve-phone-input>");
   action.textContent="Сохранить";
   return;
 }
 window.value=el.value;
 if (section.dataset.state==="A"){
    section.dataset.state="B";
    section.querySelector("div").remove();
 } else action.parentNode.textContent=el.value;
}
</script>"""


@pytest.fixture
def context(browser, monkeypatch, tmp_path):
    monkeypatch.setenv("THANKS_RESERVE_DIR", str(tmp_path))
    monkeypatch.setattr(phones, "TIMEOUT", 700)
    ctx = browser.new_context(offline=True, service_workers="block")
    ctx._theme_session, ctx._theme_probes = "local", []
    yield ctx
    ctx.close()


def prepare(context, url, markup, mode):
    page = context.new_page()
    posts = []
    bee = url != GPON
    scope = "beeline" if bee else "mts_gpon_ab"
    driver = importlib.import_module("scenarios." + scope)

    def respond(route):
        req = route.request
        if req.method == "GET":
            return route.fulfill(content_type="text/html; charset=utf-8", body=markup)
        posts.append(req.url)
        if req.url == url + "api/orders":
            return route.fulfill(json={"success": True, "beelineUuid": "local-app"})
        if req.url == url + "api/orders/phone-change":
            return route.fulfill(status=503 if mode == "lost" else 204)
        return route.abort()

    context.route("**/*", respond)
    page.goto(url)
    page._beeline_next = bee
    page._use_mts_next_locators = not bee
    page._gpon_signal = ("Next", "dom_next")
    cfg = {"base_url": url, "_brand_scope": scope}
    run = results.FormResults(driver, page, cfg)
    token = results._current.set(run)
    try:
        run.begin("connection", "connection_card")
        assert results.start_submit() == 1
        page.evaluate("""async mode => {
            const order={Phone:"71111111111",Place:mode==="house"?"В частный дом":"В квартиру",attempt_id:mode==="no_offer"?undefined:"local-attempt"};
            await (await fetch("/api/orders",{method:"POST",body:JSON.stringify(order),
                headers:{"Content-Type":"application/json"}})).json();
        }""", mode)
        page.goto(url + ("thanks" if url == BEE else "tilda/form1/submitted"))
        page.evaluate("""mode => {
            window.swap=mode==="swap";
            sessionStorage.setItem("beeline-phones:v1",JSON.stringify({
                uuid:mode==="foreign"?"another":"local-app",original:"+71111111111",primary:[],reserve:[]}));
            sessionStorage.setItem("old_landings_frontend_mts_submitted_home_lead_v1",
                JSON.stringify({version:1,kind:"mts-home",phone:"71111111111",place:"В квартиру"}));
            if (mode==="business" || mode==="house") {
                document.querySelector("section").dataset.state=mode==="house"?"C":"D";
                if(mode==="house") {
                    const k="old_landings_frontend_mts_submitted_home_lead_v1";
                    sessionStorage.setItem(k,JSON.stringify({...JSON.parse(sessionStorage.getItem(k)),place:"В частный дом"}));
                }
            }
        }""", mode)
        results.submit_confirmed(PRIMARY)
    finally:
        results._current.reset(token)
        if run.order:
            run.order.close()
    assert not any(raw in json.dumps(run.events) for raw in (PRIMARY, RESERVE, "local-app", "local-attempt"))
    return page, posts, run.events[-1]["reserve_phone"]


@pytest.mark.parametrize("url", [BEE, "https://beeline-internet.online/"])
@pytest.mark.parametrize("mode", ["success", "foreign", "swap", "lost"])
def test_beeline_next_uses_only_current_home_order(context, url, mode):
    page, posts, result = prepare(context, url, BEE_HTML, mode)
    assert result["status"] == ("passed" if mode == "success" else "failed")
    assert page.locator("#business-thanks-reserve").input_value() == ""
    assert posts == [url + "api/orders"] + ([url + "api/orders/phone-change"]
                                            if mode in ("success", "lost") else [])


@pytest.mark.parametrize("mode", ["success", "business", "house", "no_offer"])
def test_gpon_next_never_infers_persistence_from_the_ui(context, mode):
    page, posts, result = prepare(context, GPON, MTS_HTML, mode)
    assert posts == [GPON + "api/orders"] and not page.evaluate("window.submitted")
    if mode == "business":
        assert result["status"] == "skipped" and not page.evaluate("window.value")
    else:
        assert result["status"] == "incomplete" and result["ui_checked"]
        assert page.evaluate("window.value") == "+7" + RESERVE
