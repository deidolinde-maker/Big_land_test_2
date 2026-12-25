"""Regression cases for the two CF7 transports and delayed phone masks."""
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from landing_checks.runtime import Incomplete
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
    if persistent:
        with pytest.raises(Incomplete, match="Маска"):
            run_validation(fake, case, 1, data, lambda _: None)
        assert not data["clicked"] and not sent
    else:
        run_validation(fake, case, 1, data, lambda _: None)
        assert data["clicked"] and len(sent) == 1 and data["phone_after_blur"]["retained"]
    assert data["phone_entries"] == 2
