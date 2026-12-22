"""Run with python -m pytest offline --confcutdir=offline, without a real page."""
import importlib
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import allure
import pytest

from config.brand_scope import available_brand_scopes


@pytest.fixture(params=available_brand_scopes())
def scenario(request, monkeypatch):
    driver = importlib.import_module(f"scenarios.{request.param}")
    page = SimpleNamespace(url="https://local.invalid/", locator=MagicMock(), wait_for_timeout=Mock(),
                           _console_site_version="fixture")
    page.locator.return_value.filter.return_value.first.count.return_value = 1
    cfg = dict(base_url=page.url, _source_mode="url_file", _service_mode="core",
               _expected_form_types=["checkaddress", "connection"])
    evidence = []
    attach = allure.attach

    def capture(body, *args, **kwargs):
        if kwargs.get("name") == "form-results":
            evidence.append(json.loads(body))
        attach(body, *args, **kwargs)

    monkeypatch.setattr(allure, "attach", capture)
    for name in ("send_step_alert", "queue_alert_event", "log_error", "goto_or_handle_step",
                 "close_overlays", "close_popup_or_page", "accept_cookie_banner", "close_mobile_burger_menu"):
        monkeypatch.setattr(driver, name, Mock())
    for name, value in dict(
        safe_goto=(True, False, ""), submit_with_confirmation=True, verify_thanks_close_and_return=(True, ""),
        fill_form=True, find_submit=MagicMock(), popup_wait_timeout_ms=5, popup_click_settle_ms=1,
        wait_for_popup_with_fields=("connection", MagicMock()), detect_service_place_values=["one", "two"],
        collect_popup_buttons=[dict(form_hint="connection", trigger_kind="button", text="entry")] * 2,
    ).items():
        monkeypatch.setattr(driver, name, Mock(return_value=value))
    return driver, page, cfg, evidence


def test_mixed(scenario, monkeypatch):
    driver, page, cfg, reports = scenario
    monkeypatch.setattr(driver, "process_checkaddress_form", Mock(return_value=(0, 1, "absent")))
    with pytest.raises(AssertionError, match="checkaddress"):
        driver.run_site_scenario(page, cfg)
    report, = reports
    assert report["status"] == "failed"
    assert [(a["form"], a["status"]) for a in report["attempts"]] == [
        ("checkaddress", "failed"), ("connection", "confirmed")]
    assert report["attempts"][1]["service"] == "one"
    driver.submit_with_confirmation.assert_called_once()
    driver.send_step_alert.assert_not_called()


def test_popup_failure_after_success(scenario):
    driver, page, cfg, reports = scenario
    driver.submit_with_confirmation.side_effect = [True, False, False]
    with pytest.raises(AssertionError, match="connection.*no_confirmation"):
        driver.run_site_scenario(page, cfg)
    assert reports[0]["attempts"][0]["status"] == "confirmed"
    driver.send_step_alert.assert_not_called()


@pytest.mark.parametrize("kind", ["checkaddress", "popup", "inline", "undecided", "auto_profit"])
def test_thanks_failure_does_not_resubmit(scenario, kind, monkeypatch):
    driver, page, cfg, reports = scenario
    cfg["_expected_form_types"] = [{"popup": "connection", "inline": "connection",
                                    "auto_profit": "profit"}.get(kind, kind)]
    if kind in ("inline", "undecided"):
        driver.collect_popup_buttons.return_value = []
    if kind == "undecided":
        monkeypatch.setattr(driver.entries, "undecided_form", Mock(return_value=MagicMock()))
    if kind == "auto_profit":
        driver.wait_for_popup_with_fields.return_value = ("profit", MagicMock())
    driver.verify_thanks_close_and_return.return_value = (False, "return failed")
    with pytest.raises(AssertionError, match="thanks_return"):
        driver.run_site_scenario(page, cfg)
    assert [x["status"] for x in reports[0]["attempts"]] == ["confirmed", "return_failed"]
    driver.submit_with_confirmation.assert_called_once()


def test_retry_and_optional(scenario, monkeypatch):
    driver, page, cfg, reports = scenario
    cfg.update(_expected_form_types=["connection", "undecided"], _optional_expected_form_types=["undecided"])
    monkeypatch.setattr(driver, "process_inline_undecided_form", Mock(return_value=(0, 0, None, set())))
    driver.submit_with_confirmation.side_effect = [False, True]
    driver.run_site_scenario(page, cfg)
    assert [x["status"] for x in reports[0]["attempts"]] == ["failed", "confirmed", "not_applicable"]
    assert reports[0]["attempts"][1]["attempt"] == 2
    driver.send_step_alert.assert_not_called()


def test_prepare_only(scenario, monkeypatch):
    driver, page, cfg, reports = scenario
    monkeypatch.setattr(driver, "REALLY_SUBMIT", False)
    driver.run_site_scenario(page, cfg)
    assert [x["status"] for x in reports[0]["attempts"]] == ["prepared", "prepared"]
    driver.submit_with_confirmation.assert_not_called()


def test_two_services_independent(scenario):
    driver, page, cfg, reports = scenario
    cfg.update(_service_mode="all", _expected_form_types=["connection"])
    driver.submit_with_confirmation.side_effect = [True, False]
    with pytest.raises(AssertionError, match="connection.*two"):
        driver.run_site_scenario(page, cfg)
    assert driver.submit_with_confirmation.call_count == 2


def test_no_success_one_alert(scenario):
    driver, page, cfg, reports = scenario
    driver.submit_with_confirmation.return_value = False
    with pytest.raises(AssertionError, match="checkaddress.*connection"):
        driver.run_site_scenario(page, cfg)
    driver.send_step_alert.assert_called_once()
    assert driver.send_step_alert.call_args.args[3] == reports[0]["errors"]

def test_retry_within_one_submit(scenario, monkeypatch):
    driver, page, cfg, reports = scenario
    cfg["_expected_form_types"] = ["checkaddress"]

    def confirm(*args, **kwargs):
        driver.results.event("retry", "no_confirmation")
        return True

    driver.submit_with_confirmation.side_effect = confirm
    driver.run_site_scenario(page, cfg)
    assert [a["status"] for a in reports[0]["attempts"]] == ["retry", "confirmed"]
    assert not reports[0]["errors"]


def test_missing_card_after_success(scenario):
    driver, page, cfg, reports = scenario
    cfg["_expect_connection_cards"] = True
    with pytest.raises(AssertionError, match="connection_card"):
        driver.run_site_scenario(page, cfg)
    assert driver.submit_with_confirmation.call_count == 2


def test_mixed_pytest_allure_and_notification(tmp_path):
    """Let a child pytest fail for real, then use the existing offline notification parser."""
    import subprocess
    import sys
    from pathlib import Path

    import notify_from_allure as notify

    root = Path(__file__).resolve().parents[1]
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(root / 'offline')!r})\n"
        "from test_form_results import scenario\n"
        "def test_probe(scenario, monkeypatch):\n"
        "    driver, page, cfg, _ = scenario\n"
        "    monkeypatch.setattr(driver, 'process_checkaddress_form', lambda *a, **kw: (0, 1, 'missing'))\n"
        "    driver.test_mts_home_online_ab(page, cfg, 'chromium', 'none', 'desktop')\n",
        encoding="utf8",
    )
    artifacts = tmp_path / "allure"
    child = subprocess.run(
        [sys.executable, "-m", "pytest", str(probe), "--confcutdir", str(tmp_path),
         "-k", "mts_home_online_ab", "-p", "no:cacheprovider", "--alluredir", str(artifacts), "-q"],
        cwd=root, capture_output=True, timeout=40,
    )
    assert child.returncode == 1, child.stdout
    raw, = artifacts.glob("*-result.json")
    data = json.loads(raw.read_text(encoding="utf8"))
    assert data["status"] == "failed"
    attachment, = [a for a in data["attachments"] if a["name"] == "form-results"]
    history = json.loads((artifacts / attachment["source"]).read_text(encoding="utf8"))
    assert history["status"] == "failed" and history["attempts"][1]["status"] == "confirmed"
    passed, failures = notify.collect_results(artifacts)
    assert passed == 0 and len(failures) == 1
    message = notify.build_period_summary([dict(passed=passed, failed_records=failures)], "offline")
    assert "checkaddress" in message and "local.invalid" in message


def test_gpon_theme_excludes_profit(monkeypatch):
    from scenarios import mts_gpon_ab as driver

    page = SimpleNamespace(url="https://local.invalid/", _use_mts_next_locators=True)
    cfg = dict(base_url=page.url, _source_mode="url_file", _expected_form_types=["checkaddress", "profit"])
    monkeypatch.setattr(driver, "goto_or_handle_step", Mock())
    monkeypatch.setattr(driver, "close_overlays", Mock())
    monkeypatch.setattr(driver, "process_checkaddress_form", Mock(return_value=(1, 0, None)))
    monkeypatch.setattr(driver, "process_all_popups", Mock())
    driver.run_site_scenario(page, cfg)
    driver.process_all_popups.assert_not_called()
