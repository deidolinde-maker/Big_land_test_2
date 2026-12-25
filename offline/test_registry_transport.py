"""Regression cases for the two CF7 transports and delayed phone masks."""
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit

import pytest

from offline import test_beeline_ab as fixtures
from offline.test_beeline_ab import SCRIPT, synthetic
from validation.address_flow import Monitor, run_validation
from validation.registry import registry_cases
from validation.user_flow import cf7_route


BRIDGE = "/wp-admin/admin-ajax.php?action=cf7_proxy_submit_transport&cf7_form_id=1&cf7_operation="
AJAX_SCRIPT = (SCRIPT.replace("form.action+'/schema'", repr(BRIDGE + "schema"))
               .replace("fetch(form.action,", "fetch(" + repr(BRIDGE + "feedback") + ","))


@pytest.mark.parametrize("scope", ["beeline", "mts", "rtk"])
@pytest.mark.parametrize("field", ["street", "house", "phone"])
def test_ajax_active_form(browser, scope, field):
    case = next(c for c in registry_cases(scope) if c.profile == "auto" and c.field == field)
    data, sent = {}, []
    fake = synthetic(browser, ["WordPress"], sent, AJAX_SCRIPT)
    run_validation(fake, case, 1, data, lambda _: None)
    assert data["cf7_transport"] == ["ajax"] and data["visible_error"]
    assert len(sent) == 1 and sent[0].endswith(BRIDGE + "feedback")
    assert data["form_result"] == "invalid"
    assert data["attempt_details"] == [dict(kind="cf7_feedback", same_origin=True, blocked=False)]


@pytest.mark.parametrize("change", [
    "schema&cf7_form_id=2", "schema&cf7_operation=feedback", "orders", "",
])
def test_reject_ambiguous_ajax(change):
    assert cf7_route(urlsplit(BRIDGE + change)) is None


@pytest.mark.parametrize("bad_schema", ["different_form", "foreign", "failed", "post"])
def test_reject_unrelated_schema(bad_schema):
    origin = "https://example.invalid"
    observer = Monitor(SimpleNamespace(on=lambda *args: None), origin)
    schema = BRIDGE + "schema"
    if bad_schema == "different_form":
        schema = schema.replace("id=1", "id=2")
    host = "https://other.invalid" if bad_schema == "foreign" else origin
    req = SimpleNamespace(method="POST" if bad_schema == "post" else "GET")
    observer.response(SimpleNamespace(url=host + schema, ok=bad_schema != "failed", request=req))
    assert "1" not in observer.cf7_schemas


@pytest.mark.parametrize("mode", ["foreign", "different_id", "unknown", "repeat"])
def test_unexpected_post_is_still_an_error(mode):
    origin = "https://example.invalid"
    observer = Monitor(SimpleNamespace(on=lambda *args: None), origin)
    observer.interacting = True
    observer.endpoint = "1"
    observer.schema_routes.add(("ajax", "1"))
    url = origin + BRIDGE + "feedback"
    if mode == "foreign":
        url = url.replace("example.invalid", "other.invalid")
    elif mode == "different_id":
        url = url.replace("id=1", "id=2")
    elif mode == "unknown":
        url = url.replace("cf7_proxy_submit_transport", "other")
    req = SimpleNamespace(method="POST", url=url, resource_type="fetch", is_navigation_request=lambda: False)
    observer.request(req)
    if mode == "repeat":
        observer.verify()
        observer.request(req)
    with pytest.raises(AssertionError, match="Неожиданная отправка"):
        observer.verify()


@pytest.mark.parametrize("persistent", [False, True])
def test_mask_drops_digit_before_submit(browser, persistent):
    case = next(c for c in registry_cases("mts") if c.field == "street")
    hook = """<script>
        const tel = document.querySelector('input[type=tel]');
        tel.addEventListener('blur', () => tel.value = tel.value.slice(0,-1), {once:ONCE});
    </script>""".replace("ONCE", "false" if persistent else "true")
    data, sent = {}, []
    fake = synthetic(browser, ["WordPress"], sent, AJAX_SCRIPT + hook)
    with pytest.raises(AssertionError, match="Маска"):
        run_validation(fake, case, 1, data, lambda _: None)
    assert not data["clicked"] and not sent and data["phone_entries"] == 1
    assert data["phone_before_blur"]["retained"] and not data["phone_after_blur"]["retained"]


# WordPress inserts a protected prefix. Clearing it leaves a selection over the
# prefix, so replacing it consumes one typed character in the real mask.
PREFIX = """<script>
    const input = document.querySelector('input[type=tel]');
    input.onfocus = () => {if (!input.value) input.value = '+7 (';};
    input.onkeydown = e => {
        if (e.key==='Backspace' && input.selectionStart===0) e.preventDefault();
        if (/^[0-9]$/.test(e.key) && input.selectionStart===0 && input.selectionEnd===4) {
            e.preventDefault();
            input.setSelectionRange(4,4);
        }
    };
</script>"""


def mts_next_html():
    return (fixtures.NEXT.replace('aria-label="Улица"', 'data-testid="mts-address-street-input"')
            .replace('aria-label="Дом"', 'data-testid="mts-address-house-input"'))


def floating_bar(permanent=False):
    top = "position:fixed" if permanent else "position:absolute"
    return """<style>
        body {min-height:210vh}
        button[type=submit] {TOP; top:87vh; left:40%; height:40px}
        aside {position:fixed; bottom:0; left:0; width:100%; height:20vh; z-index:100}
    </style><aside>Быстрое подключение</aside>""".replace("TOP", top)


def barnaul_browser(browser, sent, mode="ok"):
    # Show a stale suggestion in a different list before the actual answer.
    script = AJAX_SCRIPT + PREFIX + """<script>
    const streetInput = document.querySelector('#street');
    const list = document.querySelector('#street-list');
    const wrong = document.createElement('div');
    wrong.className = 'autocomplete-item';
    wrong.textContent = 'Ленина Барнаул';
    wrong.onclick = () => document.body.innerHTML = '';
    list.before(wrong);
    streetInput.oninput = async () => {
        if (streetInput.value !== 'Ленина' || 'MODE' === 'no_request') return;
        await fetch('/wp-admin/admin-ajax.php?action=cf7_proxy_streets&query=Лен');
        await fetch('/wp-admin/admin-ajax.php?action=cf7_proxy_streets&query=Ленина');
        if ('MODE' === 'hidden') return;
        setTimeout(() => {
            wrong.remove();
            const option = list.firstElementChild;
            option.textContent = 'пр-кт Ленина г Барнаул';
            list.hidden = false;
            option.onclick = () => {
                document.forms[0].IStreet.value = 'MODE' === 'wrong_id' ? '9' : '5';
                list.hidden = true;
                document.querySelector('#house').readOnly = false;
            };
        }, 100);
    };
    </script>""".replace("MODE", mode)
    fake = synthetic(browser, ["WordPress"], sent, script)

    def new_context(**kwargs):
        ctx = fake.new_context(**kwargs)

        def streets(route):
            row = {"data": {"street_id": 5, "full": "Ленина пр-кт",
                            "region_url": "other" if mode == "wrong_city" else "barnaul"}}
            rows = [] if mode == "empty" or "Ленина" not in unquote(route.request.url) else [row]
            route.fulfill(status=503 if mode == "http" else 200, json={"data": rows})

        ctx.route("**/admin-ajax.php?action=cf7_proxy_streets&*", streets)
        return ctx
    return SimpleNamespace(new_context=new_context)


@pytest.mark.parametrize("mode,reason", [
    ("no_request", "запрос подсказок не появился"),
    ("http", "Ошибка сервиса"),
    ("empty", "Нет подходящей улицы"),
    ("wrong_city", "Нет подходящей улицы"),
    ("hidden", "нет подсказки в форме"),
    ("wrong_id", "не соответствует подсказкам"),
])
def test_barnaul_street_failure_before_submission(browser, monkeypatch, mode, reason):
    from validation import address_flow
    monkeypatch.setattr(address_flow, "STREET_RESPONSE_MS", 2500)
    monkeypatch.setattr(address_flow, "STREET_RENDER_MS", 600)
    case = next(c for c in registry_cases("mts") if "barnaul" in c.url and c.field == "phone")
    data, sent = {}, []
    with pytest.raises(AssertionError, match=reason):
        run_validation(barnaul_browser(browser, sent, mode), case, 1, data, lambda _: None)
    assert not data["clicked"] and not sent and not data["attempts"]
    assert data["street_lookup"]["request_seen"] == (mode != "no_request")


def skipped_mts():
    # Profiles assigned to the 20 cases in Jenkins build 2, independent of today's A/B draw.
    yield from ((c, "WordPress") for c in registry_cases("mts"))
    for c in registry_cases("mts_gpon_ab"):
        path = urlsplit(c.url).path.strip("/")
        if (path in ("", "samara") and c.field == "street"
                or path == "sankt-peterburg" and c.field == "house"):
            yield c, "WordPress"
        elif path in ("moskva", "sankt-peterburg") and c.field == "street":
            yield c, "MTS Next"


@pytest.mark.parametrize("case,version", [
    pytest.param(c, v, id=c.id) for c, v in skipped_mts()
])
def test_mts_mask_and_floating_bar(browser, monkeypatch, case, version):
    sent, data = [], {}
    if "barnaul" in case.url and case.field != "street":
        fake = barnaul_browser(browser, sent)
    elif version == "WordPress":
        fake = synthetic(browser, ["WordPress"], sent, AJAX_SCRIPT + PREFIX)
    else:
        monkeypatch.setattr(fixtures, "NEXT", mts_next_html())
        fake = synthetic(browser, ["Next"], sent, SCRIPT + floating_bar())
    run_validation(fake, case, 1, data, lambda _: None)
    assert data["actual_version"] == version and data["phone_entries"] == 1
    if "barnaul" in case.url and case.field != "street":
        assert data["street_lookup"] == dict(request_seen=True, http_status=200,
                                              count=1, matches=1, selected=True)
    assert data["clicked"] and data["visible_error"]
    if version == "WordPress":
        assert data["phone_after_blur"]["digits"] == (10 if case.field == "phone" else 11)
        assert len(sent) == 1 and data["form_result"] == "invalid"
    else:
        assert data["submit_obstruction"] == "плавающая панель"
        assert data["submit_after_scroll"] is None
        assert not sent and data["form_result"] == "no_submit"


def test_mts_permanent_obstruction_fails_without_click(browser, monkeypatch):
    case = next(c for c, v in skipped_mts() if v == "MTS Next")
    monkeypatch.setattr(fixtures, "NEXT", mts_next_html())
    sent, data = [], {}
    fake = synthetic(browser, ["Next"], sent, SCRIPT + floating_bar(permanent=True))
    with pytest.raises(AssertionError, match="перекрыта"):
        run_validation(fake, case, 1, data, lambda _: None)
    assert data["submit_after_scroll"] and not data["clicked"] and not sent


def test_mts_phone_reset_by_address_is_not_retyped(browser):
    case = next(c for c in registry_cases("mts") if c.field == "house")
    hook = """<script>h.addEventListener('blur', () => input.value='', {once:true})</script>"""
    data, sent = {}, []
    fake = synthetic(browser, ["WordPress"], sent, AJAX_SCRIPT + PREFIX + hook)
    with pytest.raises(AssertionError, match="Номер изменился"):
        run_validation(fake, case, 1, data, lambda _: None)
    assert data["phone_entries"] == 1 and not data["clicked"] and not sent
