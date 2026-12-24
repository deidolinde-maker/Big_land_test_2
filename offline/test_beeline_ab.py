"""Browser tests backed exclusively by synthetic pages. No network fallback."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from landing_checks.run import plan
from landing_checks.runtime import Incomplete
from offline.test_landing_checks import FORM
from validation import beeline_ab as ab
from validation.user_flow import test_number as number_for

NEXT = """<main><form>
<button type=button aria-label="Город" onclick="void 0">Москва</button>
<input aria-label="Улица"><input aria-label="Дом">
<input type=tel aria-label="Мобильный телефон">
<button type=submit>Проверить</button></form></main>"""
SCRIPT = """<script>
{
 const form = document.forms[0], wp = !!form._wpcf7;
 const [street,house] = form.querySelectorAll('input:not([type])');
 const alert = document.createElement('span');
 alert.setAttribute('role','alert');
 form.append(alert);
 if (wp) fetch(form.action+'/schema').then(()=>form.wpcf7={schema:{}});
 for(const [field,key] of [[street,'street'], [house,'house']]){
   const menu = document.createElement('div');
   menu.setAttribute('role','option');
   menu.innerText='Подсказка';
   menu.hidden=true;
   form.append(menu);
   field.oninput=()=>{
     menu.hidden=true;
     if(field.value==='8383'||field.value==='РязанскийРязанский'){
       if(wp) fetch('/wp-admin/admin-ajax.php?action='+key+'&query='+encodeURIComponent(field.value));
       else fetch('/api/address/'+(key==='street'?'streets':'house'),{
         method:'POST',body:JSON.stringify({query_data:{query:field.value}})});
     }else menu.hidden=false;
   };
   menu.onclick=()=>{
     if (wp) form[key==='street'?'IStreet':'IHouse'].value='5';
     menu.hidden=true;
     house.readOnly=false;
   };
 }
 form.onsubmit=async e=>{
    e.preventDefault();
    if (wp) {
      form.dataset.status='submitting';
      await fetch(form.action,{method:'POST'});
      form.dataset.status='invalid';
    }
    alert.innerText='Ошибка ввода';
 };
}
</script>"""


def synthetic(browser, versions, sent, script=SCRIPT):
    versions = iter(versions)

    def new_context(**kwargs):
        assert not any(k in kwargs for k in ("storage_state", "record_video_dir"))
        ctx = browser.new_context(service_workers="block", **kwargs)
        version = next(versions)
        html = {"Next": NEXT, "WordPress": FORM, "both": NEXT + FORM}[version]

        def respond(route):
            req = route.request
            if req.resource_type == "document":
                route.fulfill(content_type="text/html; charset=utf-8", body=html+script)
            else:
                if req.method == "POST" and "/api/address/" not in req.url:
                    sent.append(req.url)
                route.fulfill(json={"data": []})
        ctx.route("**/*", respond)
        return ctx
    return SimpleNamespace(new_context=new_context)


def test_ab_registry():
    (scope, target, cases), = plan("validation", "beeline-ab")
    assert scope == "beeline" and target.endswith("test_beeline_ab.py")
    assert len(cases) == len({c.id for c in cases}) == 21
    versions = {
        "beeline-internet.online": ("WordPress", "Next"),
        "online-beeline.ru": ("WordPress", "Next"),
        "beeline-home.online": ("WordPress",),
        "beeline-ru.pro": ("WordPress",),
        "beelline-internet.ru": ("WordPress",),
    }
    assert {(c.url, c.profile, c.field) for c in cases} == {
        (f"https://{host}/", version, field)
        for host, profiles in versions.items() for version in profiles
        for field in ("street", "house", "phone")
    }
    with pytest.raises(Incomplete):
        number_for(replace(cases[0], url="https://example.invalid/"))


@pytest.mark.parametrize("case", ab.ab_cases()[:6], ids=lambda c:c.id)
def test_each_combination(browser, case):
    wrong = next(v for v in ab.VERSIONS if v != case.profile)
    sent, images, data = [], [], {}
    ab.run_variant(synthetic(browser, [wrong, case.profile], sent), case, 2, data, images.append)
    assert data["versions"] == [wrong, case.profile]
    assert data["actual_version"] == case.profile
    assert data["clicked"] and data["messages"] == ["Ошибка ввода"] and len(images) == 1
    assert len(sent) == int(case.profile == "WordPress")
    assert data["form_result"] == ("invalid" if sent else "no_submit")


def test_wordpress_only_never_retries_or_accepts_next(browser):
    case = next(c for c in ab.ab_cases() if c.url == "https://beeline-home.online/")
    with pytest.raises(Incomplete):
        number_for(replace(case, profile="Next", id=case.id.replace("WordPress", "Next")))
    data, sent = {}, []
    with pytest.raises(Incomplete, match="не получена"):
        ab.run_variant(synthetic(browser, ["Next"], sent), case, 6, data, None)
    assert data["versions"] == ["Next"] and not sent and not data["clicked"]


def test_missing_version_never_clicks(browser):
    data, sent = {}, []
    with pytest.raises(Incomplete, match="не получена"):
        ab.run_variant(synthetic(browser, ["WordPress", "both"], sent), ab.ab_cases()[3],
                       2, data, None)
    assert data["versions"] == ["WordPress", "unknown"]
    assert not sent and not data["clicked"]


@pytest.mark.parametrize("change,reason", [
    ("alert.hidden=true;", "Нет видимого"),
    ("await fetch('/api/orders',{method:'POST'});", "Неожиданная отправка"),
])
def test_next_rejects_hidden_error_or_submission(browser, change, reason):
    script = SCRIPT.replace("alert.innerText=", change+"alert.innerText=")
    sent, data = [], {}
    with pytest.raises(AssertionError, match=reason):
        ab.run_variant(synthetic(browser, ["Next"], sent, script), ab.ab_cases()[3], 3, data, lambda _: None)
    assert len(data["versions"]) == 1 and data["clicked"]
