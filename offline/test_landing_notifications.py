"""Exercise Telegram formatting without credentials or delivery."""
import json
from types import SimpleNamespace

import pytest

import notify_from_allure as brand
from landing_checks import notify


@pytest.fixture
def run(tmp_path, monkeypatch):
    env = dict(JOB_NAME="landing-form-validation", CHECK_SUITE="validation", CHECK_GROUP="registry",
               BUILD_URL="https://jenkins.example/job/forms/7/", BUILD_NUMBER="7",
               CHECK_RESULT="SUCCESS", LAST_FAILED="false", REPORT_ROOT=str(tmp_path))
    cases = []
    monkeypatch.setattr("landing_checks.run.plan", lambda *_: [("demo", "", cases)])
    monkeypatch.setattr(brand, "now_msk_text", lambda: "10:00 (МСК)")

    def add(status, field="house", site="demo.example", **extra):
        key = f"case-{len(cases)}"
        cases.append(SimpleNamespace(id=key, url=f"https://{site}/", field=field))
        folder = tmp_path / "demo" / "allure"
        folder.mkdir(parents=True, exist_ok=True)
        data = dict(case_id=key, **extra)
        source = key + "-attachment.json"
        (folder / source).write_text(json.dumps(data))
        result = dict(status=status, parameters=[dict(name="case_id", value=repr(key))],
                      statusDetails={"trace": "SECRET-TRACE"},
                      attachments=[dict(name="result", source=source)])
        path = folder / (key + "-result.json")
        path.write_text(json.dumps(result))
        return path
    return env, add


def test_summary_matches_main_template(run, tmp_path):
    env, add = run
    path = add("passed")
    (tmp_path / "combined").mkdir()
    (tmp_path / "combined" / path.name).write_bytes(path.read_bytes())
    text = notify.message(env)
    assert text.startswith("✅ Глобальный автотест валидации форм завершён (10:00 (МСК))")
    assert "✔️ Успешных: 1" in text and "❌ Ошибок: 0" in text
    assert "🏷️ Скоуп: landing-form-validation · registry · №7" in text
    assert brand.ERROR_MENTION not in text and "Восстановлено" not in text
    assert brand.ERROR_MENTION not in notify.message(dict(env, LAST_FAILED="true"))
    assert brand.summary_header("форм заявок", "rtk", False) == [
        "✅ Глобальный автотест форм заявок завершён (10:00 (МСК))", "", "🏷️ Скоуп: rtk"]


@pytest.mark.parametrize("status", ["failed", "broken", "skipped"])
def test_grouping_and_single_mention(run, status):
    env, add = run
    for field in ("street", "phone"):
        add(status, field, actual_version="WordPress", reason="Не подтверждена активная форма")
    text = notify.message(dict(env, LAST_FAILED="true", CHECK_RESULT="FAILURE"))
    assert text.splitlines()[0] == brand.ERROR_MENTION and text.count(brand.ERROR_MENTION) == 1
    assert "Восстановлено" not in text and "SECRET-TRACE" not in text
    assert text.count("🌐 Лендинг: demo.example") == 1
    assert "Несуществующая улица, Неполный номер телефона (WordPress)" in text
    assert "📌 Детали: Не подтверждена активная форма" in text
    if status == "skipped":
        assert "Пропущено: 2" in text and "Неполное покрытие" in text and "Ошибок: 0" in text
    else:
        assert "Лендингов с ошибками: 1" in text and "Ошибок: 2" in text


def test_ui_and_footer_details(run):
    env, add = run
    add("failed", field="", stage="tracking", reason="AssertionError",
        observed=[dict(block="footer", clickable=False)])
    text = notify.message(dict(env, CHECK_SUITE="ui_checks", CHECK_GROUP="phones"))
    assert "телефонов и коллтрекинга" in text and "в футере недоступна" in text
    assert "AssertionError" not in text and text.startswith(brand.ERROR_MENTION)


@pytest.mark.parametrize("problem", ["empty", "missing", "duplicate", "malformed", "jenkins"])
def test_incomplete_or_failed_job_never_recovers(run, problem):
    env, add = run
    env["LAST_FAILED"] = "true"
    if problem != "empty":
        path = add("passed")
        if problem == "missing":
            add("passed").unlink()
        elif problem == "duplicate":
            path.with_name("second-result.json").write_bytes(path.read_bytes())
        elif problem == "malformed":
            path.write_text("{")
        elif problem == "jenkins":
            env["CHECK_RESULT"] = "FAILURE"
    text = notify.message(env)
    assert text.startswith(brand.ERROR_MENTION) and "Восстановлено" not in text
    expected = "Ошибка сборки Jenkins" if problem == "jenkins" else "Неполное покрытие"
    assert expected in text


def test_mass_skips_still_show_the_cause(run):
    env, add = run
    for i in range(12):
        add("skipped", site=f"demo{i}.example", reason="Не подтверждена активная форма")
    text = notify.message(env)
    assert "• Не подтверждена активная форма — 12" in text
    assert "Ещё групп в Allure: 4" in text


def test_limit_and_redaction(run):
    env, add = run
    for i in range(50):
        add("failed", site=f"page{i}.example", reason="token=SECRET @another_bot +70000000000")
    text = notify.message(dict(env, JOB_NAME="form <qa> & test"))
    assert "SECRET" not in text and "another_bot" not in text and "70000000000" not in text
    assert "form &lt;qa&gt; &amp; test" in text and "Ещё групп в Allure" in text
    assert len(text) <= brand.MAX_MESSAGE_LEN
    assert "🔗 Jenkins:\n" + env["BUILD_URL"] in text
    assert text.endswith("📊 Allure:\n" + env["BUILD_URL"] + "allure/")
