"""Loopback fixtures for the three negative user journeys."""
import pytest

from landing_checks import run
from landing_checks.run import plan
from landing_checks.runtime import Incomplete, Unavailable
from offline.test_landing_checks import FORM, local, server
from validation.config import pilot_cases as cases
from validation.flow import validate
from validation.negative import is_highlighted

PARTIAL = next(c for c in cases("phone") if c.action == "partial")
MISSING = cases("missing_address")


def test_removing_red_border_does_not_count_as_highlight():
    normal = dict(border="", outline="", shadow="none", background="white", invalid=False)
    error = dict(normal, border="1px solid red", invalid=True)
    assert is_highlighted(error, normal)
    assert not is_highlighted(normal, error)


def test_focused_selection(monkeypatch):
    monkeypatch.setattr(run, "cases", cases)
    (_, _, selected), = plan("validation", "negative")
    assert sorted(c.id for c in selected) == sorted(c.id for c in [*MISSING, PARTIAL])


def lookup_fixture(page, field, payload, status=200):
    # Only the suggestion route is local. The context guard still blocks every submission.
    page.route("**/wp-json/cf7proxy/v1/*", lambda route: route.fulfill(status=status, json=payload))
    page.set_content(FORM.replace(
        "<input aria-required=true readonly id=house class=checkaddress_address_house>",
        "<span class=wpcf7-form-control-wrap><input aria-required=true readonly id=house "
        "class=checkaddress_address_house><span role=alert hidden>Выберите дом</span></span>"
    ).replace("if (bad === p)", "if (bad === h) h.nextElementSibling.hidden = false; if (bad === p)"))
    page.evaluate("""key => {
        const el=key==='street'?s:h;
        el.oninput=()=> {
            sl.hidden=hl.hidden=true;
            fetch('/wp-json/cf7proxy/v1/'+key+'s?query='+encodeURIComponent(el.value)
                +'&street_id='+f.IStreet.value);
        };
    }""", field)


@pytest.mark.parametrize("case", MISSING, ids=lambda x: x.id)
def test_missing_address(local, case):
    page, guard, received = local
    lookup_fixture(page, case.field, {"data": []})
    data = {}
    validate(page, guard, case, data)
    assert data["id_clear"] and data["suggestions"] == 0
    assert data["highlighted"] and data["visible_error"] and data["client_blocked"]
    assert data["clicked"] and not guard.events and "POST" not in received


@pytest.mark.parametrize("payload,status,problem", [
    ({"data": ["match"]}, 200, Incomplete), ({"data": []}, 503, Unavailable),
    ({"error": "failed"}, 200, Unavailable), ({"data": None}, 200, Unavailable),
])
def test_lookup_must_prove_no_match(local, payload, status, problem):
    page, guard, received = local
    lookup_fixture(page, "street", payload, status)
    with pytest.raises(problem):
        validate(page, guard, MISSING[0], {})
    assert not guard.events and "POST" not in received


@pytest.mark.parametrize("css,highlight,text", [
    ("[role=alert]{display:none}", True, False),
    ("[role=alert]{opacity:0}", True, False),
    ("input[aria-invalid=true]{border:2px inset!important}", False, True),
])
def test_visible_text_required_highlight_optional(local, css, highlight, text):
    page, guard, received = local
    page.set_content(FORM + "<style>input{border:2px inset}" + css + "</style>")
    data = {}
    if text:
        validate(page, guard, PARTIAL, data)
    else:
        with pytest.raises(AssertionError, match="нет видимого сообщения"):
            validate(page, guard, PARTIAL, data)
    assert data["highlighted"] is highlight and data["visible_error"] is text
    assert not guard.events and "POST" not in received


@pytest.mark.parametrize("scope", ["all", "other", "target", "none"])
def test_general_error_regardless_of_highlights(local, scope):
    page, guard, received = local
    page.set_content(FORM)
    page.evaluate("""scope => {
        f.insertAdjacentHTML('beforeend','<div class="wpcf7-response-output" hidden>Проверьте данные</div>');
        f.onsubmit = event => {
            event.preventDefault();
            const marked = {all:[s,h,p], other:[h], target:[p], none:[]}[scope];
            marked.forEach(e => e.setAttribute('aria-invalid','true'));
            f.querySelector('.wpcf7-response-output').hidden = false;
        };
    }""", scope)
    data = {}
    validate(page, guard, PARTIAL, data)
    assert data["highlighted_fields"] == {
        "all": ["street", "house", "phone"], "other": ["house"], "target": ["phone"], "none": []
    }[scope]
    assert data["general_error_visible"] and not data["error_fields"]
    assert not guard.events and "POST" not in received


def test_post_fails_even_when_error_is_visible(local):
    page, guard, received = local
    page.set_content(FORM + """<script>
        f.addEventListener('submit',()=>fetch(f.action,{method:'POST'}).catch(()=>{}))
        </script>""")
    data = {}
    with pytest.raises(AssertionError):
        validate(page, guard, PARTIAL, data)
    assert data["highlighted"] and data["visible_error"] and not data["client_blocked"]
    assert len(guard.events) == 1 and "POST" not in received
