"""Use real loopback HTTP to prove that user mode lets the browser request through."""
from dataclasses import replace

import pytest

from landing_checks import run
from landing_checks.run import plan
from landing_checks.runtime import Incomplete
from offline.test_landing_checks import FORM, server
from scenarios.beeline import PHONE_TEST_VALUE
from validation import user_flow
from validation.config import pilot_cases as cases
from validation.flow import validate


def test_user_scope(monkeypatch):
    monkeypatch.setattr(run, "cases", cases)
    monkeypatch.setattr(user_flow, "cases", cases)
    (_, _, selected), = plan("validation", "user")
    assert sorted((x.action, x.field) for x in selected) == [
        ("missing", "house"), ("missing", "street"), ("partial", "phone")]
    for case in selected:
        value = user_flow.test_number(case)
        assert value == (PHONE_TEST_VALUE[:-1] if case.field == "phone" else PHONE_TEST_VALUE)
        with pytest.raises(Incomplete):
            user_flow.test_number(replace(case, url="https://example.invalid/"))
    with pytest.raises(Incomplete):
        user_flow.test_number(cases("required_fields")[0])


@pytest.mark.parametrize("status,exc", [
    ("invalid", None), ("sent", AssertionError), ("spam", Incomplete),
    ("invalid_silent", AssertionError), ("invalid_first_error", None),
])
def test_real_loopback_feedback(browser, server, status, exc, monkeypatch):
    monkeypatch.setattr(user_flow, "cases", cases)
    url, received = server
    received.clear()
    context = browser.new_context()
    try:
        observer = user_flow.Observation(context, url)
        page = context.new_page()
        page.goto(url)
        page.set_content(FORM)
        assert page.evaluate("fetch(f.action+'/schema').then(r=>r.ok)")
        page.evaluate("""status => {
            f.onsubmit = async e => {
                e.preventDefault();
                f.dataset.status = 'submitting';
                const r = await fetch(f.action, {method:'POST'});
                if (!r.ok) return;
                f.dataset.status = status.split('_')[0];
                if (status === 'invalid_first_error') {
                    // The form shows just the first error, without changing input styling.
                    s.nextElementSibling.textContent = 'Выберите улицу из списка';
                    s.nextElementSibling.hidden = false;
                }
                if (status === 'invalid') {
                    p.setAttribute('aria-invalid','true');
                    p.nextElementSibling.hidden = false;
                }
            };
        }""", status)
        case = next(x for x in cases("phone") if x.action == "partial")
        data = {"user_flow": True}
        if exc:
            with pytest.raises(exc):
                validate(page, observer, case, data)
        else:
            validate(page, observer, case, data)
            assert data["visible_error"]
            assert data["highlighted"] == (status == "invalid")
            assert data["error_fields"] == (["phone"] if status == "invalid" else ["street"])
        assert data["form_result"] == status.split("_")[0]
        assert received.count("POST") == 1
        assert observer.blocked_writes == 0 and not observer.unexpected_submission()
        assert observer.attempt_details == [
            dict(kind="cf7_feedback", same_origin=True, blocked=False)]
    finally:
        context.close()
