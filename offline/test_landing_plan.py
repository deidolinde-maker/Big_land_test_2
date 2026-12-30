"""Check production plans without starting browsers or reading the external directory."""
from dataclasses import replace
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from landing_checks import run
from validation import beeline_ab, registry


@pytest.mark.parametrize("suite,group", [("validation", "registry"), ("ui_checks", "phones")])
def test_default_lists_exact_job_plan(suite, group, monkeypatch, capsys):
    expected = list(run.plan(suite, group))
    assert list(run.plan(suite, "all")) == expected
    monkeypatch.delenv("LANDING_ENV", raising=False)
    monkeypatch.setattr(sys, "argv", ["run", suite, "--list"])
    monkeypatch.setattr(run, "snapshot", lambda *_: pytest.fail("unexpected directory request"))
    monkeypatch.setattr(run.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected test execution"))
    assert run.main() == 0
    lines = capsys.readouterr().out.splitlines()
    cases = [case for _, _, batch in expected for case in batch]
    assert [line.split() for line in lines[:-1]] == [
        [case.scope, case.url, case.profile, case.action, *([case.field] if case.field else [])]
        for case in cases]
    assert lines[-1] == f"{group}: {len({case.url for case in cases})} URL, {len(cases)} проверок"


def test_retired_versioned_site_is_not_restored_by_ab(monkeypatch):
    sites = registry.build_site_configs_from_brand_scope(scope="beeline")
    removed = "https://online-beeline.ru/"
    sites.pop(removed)
    for module in (registry, beeline_ab):
        monkeypatch.setattr(module, "build_site_configs_from_brand_scope", lambda **kw: sites)
    cases = registry.registry_cases("beeline")
    assert {c.url for c in cases} == set(sites)
    assert all(c.url != removed for c in beeline_ab.ab_cases())
    assert set(beeline_ab.ab_cases()) < set(cases)


@pytest.mark.parametrize("duplicate_id", [True, False])
def test_duplicate_rejected_before_execution(monkeypatch, tmp_path, duplicate_id):
    case = registry.registry_cases("rtk")[0]
    duplicate = replace(case, url="https://fixture.invalid/") if duplicate_id else replace(case, id="copy")
    monkeypatch.setattr(run, "plan", lambda *_: [("rtk", "test.py", [case, duplicate])])
    output = tmp_path / "reports"
    monkeypatch.setenv("LANDING_ENV", "prod")
    monkeypatch.setattr(sys, "argv", ["run", "validation", "--output", str(output)])
    monkeypatch.setattr(run.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected test execution"))
    with pytest.raises(SystemExit) as error:
        run.main()
    assert error.value.code == 2
    assert not output.exists()


@pytest.mark.parametrize("suite,group", [("validation", "registry"), ("ui_checks", "phones")])
def test_default_dispatch_matches_jenkins(monkeypatch, tmp_path, suite, group):
    expected = list(run.plan(suite, group))
    calls, sheets = [], []
    monkeypatch.setattr(run, "snapshot", lambda cases: sheets.append(cases) or {})
    monkeypatch.setenv("LANDING_ENV", "prod")
    monkeypatch.setattr(sys, "argv", ["run", suite, "--output", str(tmp_path / "reports")])

    def fake_pytest(cmd, env):
        scope, target, batch = expected[len(calls)]
        calls.append(scope)
        assert cmd[3] == target and "--brand-scope=" + scope in cmd
        if suite == "validation":
            assert {"--registry-validation", "--user-flow", "--ab-attempts"} <= set(cmd)
        else:
            assert "--user-flow" not in cmd and Path(env["LANDING_SNAPSHOT"]).is_file()
        xml = Path(next(a.split("=", 1)[1] for a in cmd if a.startswith("--junitxml=")))
        xml.write_text("<testsuite>" + "".join(
            f'<testcase name="test[{c.id}-chromium]"/>' for c in batch) + "</testsuite>")
        results = xml.parent / "allure"
        results.mkdir()
        for case in batch:
            (results / (case.id + "-result.json")).touch()
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(run.subprocess, "run", fake_pytest)
    assert run.main() == 0
    assert calls == [scope for scope, _, _ in expected]
    assert sheets == ([[c for _, _, batch in expected for c in batch]] if suite == "ui_checks" else [])
