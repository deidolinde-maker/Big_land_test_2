"""03.3. No network, real orders or Jenkins credentials required."""
from types import SimpleNamespace
from unittest.mock import Mock
import json

import pytest

from config.url_loader import build_site_configs_from_brand_scope
from scenarios import form_results, theme_coverage as daily, theme_session as session
from scenarios.theme_coverage import BEELINE, GPON, HOME

DAY = "2026-12-25"
ORDER_UUID = "ffeeddcc-bbaa-4100-8000-000000000001"
OTHER_UUID = "ffeeddcc-bbaa-4100-8000-000000000002"


def event(version="legacy", form="checkaddress", service=None, status="confirmed", **extra):
    return dict(version=version, form=form, service=service, status=status,
                version_source="console", locator_mode="css", stage="submit", required=True,
                entry="inline", at=DAY + "T12:00:00+03:00", attempt=1, **extra)


def record(*events, scope=GPON, build=1, url=None):
    return dict(day=DAY, environment="prod", scope=scope, build=str(build), job="brand_" + scope,
                session="test", url=url or daily.ROOTS[scope], attempts=list(events), probes=[],
                case_id="fixture", status="passed", started_at=DAY + "T11:59:59+03:00")


def report(*records):
    return daily.summarize(records, DAY, "prod")


def test_matrix_matches_registered_urls_and_active_forms():
    keys = daily.matrix()
    assert len(keys) == 41
    assert len({k[:4] for k in keys}) == 36
    assert len({k[:3] for k in keys}) == 16
    assert len({k[1] for k in keys}) == 8
    assert not daily.target(HOME, "https://mts-home.online/")
    assert not daily.target(BEELINE, "https://online-beeline.ru/")
    for scope in daily.ROOTS:
        sites = build_site_configs_from_brand_scope(scope=scope)
        expected = {url for url in sites if url.startswith(daily.ROOTS[scope])}
        assert {k[1] for k in keys if k[0] == scope} == expected
        for url in expected:
            for version in daily.VERSIONS[scope]:
                forms = {k[3] for k in keys if k[1:3] == (url, version)}
                base = set(sites[url]["_expected_form_types"])
                assert forms == (base - {"undecided"} if scope == GPON and version == "Next" else base)
                assert "profit" not in forms


def test_repeated_version_unknown_and_prepared_cannot_fill_a_gap():
    first = record(event())
    other = record(event("Next"), build=3)
    wrong = dict(other, environment="stage")
    result = report(first, record(event(), build=2), wrong, dict(other, day="2026-12-24"),
                    record(event("unknown"), event("Next", status="prepared")))
    assert result["confirmed"] == 1 and len(result["unknown"]) == 1
    assert not result["complete"] and not result["complete_pairs"]
    assert daily.preferred_version(GPON, result) == "Next"
    assert report(first, other)["confirmed"] == 2
    assert not report()["complete"]


def test_service_failure_and_recovery_keep_history():
    flat = ("legacy", "connection", "В квартиру")
    result = report(record(event(*flat, status="failed")), record(event(*flat), build=2),
                    record(event(*flat, status="return_failed"), build=3))
    assert result["confirmed"] == 1 and result["failures"] == 2
    row, = [r for r in result["rows"] if r["history"]]
    assert [e["build"] for e in row["history"]] == ["1", "2", "3"]
    assert result["outstanding"] == 1
    assert "Ошибки за день: 2" in daily.summary_text(result)


def test_cl013_separate_from_ui():
    rows = [record(event(v, f, s), scope=scope, url=url)
            for scope, url, v, f, s in daily.matrix()]
    result = report(*rows)
    assert result["ui_complete"] and not result["complete"]
    assert result["beeline_pending"] == ["checkaddress", "connection"]
    assert daily.preferred_version(BEELINE, result) is None
    for f in result["beeline_pending"]:
        rows.append(record(event("Next", f, order_response={"linked": True}), scope=BEELINE, build=2))
    assert report(*rows)["complete"]


def test_snapshot_is_idempotent_redacted_and_separated_by_date(tmp_path, monkeypatch):
    monkeypatch.setenv("THEME_DIR", str(tmp_path))
    monkeypatch.setenv("TEST_ENV", "prod")
    monkeypatch.setattr(daily, "now", lambda: daily.datetime.fromisoformat(DAY + "T13:00:00+03:00"))
    monkeypatch.chdir(tmp_path)
    new_day = dict(event("Next"), at="2026-12-26T00:00:00+03:00")
    sample = record(event(reason="private text"), new_day)
    daily.persist(sample)
    daily.persist(sample)
    daily.persist(dict(sample, environment="stage"))
    assert len(list(daily.read_records(DAY, "prod"))) == 1
    assert len(list(daily.read_records("2026-12-26", "prod"))) == 1
    r = daily.publish()
    assert r["confirmed"] == 1
    assert "private text" not in json.dumps(r)
    assert "Покрытие неполное" in (tmp_path / "artifacts/theme-coverage/daily.txt").read_text("utf8")


@pytest.mark.parametrize("next_version,expected", [("legacy", 3), ("Next", 2)])
def test_selection_budget_new_session_no_form_call(tmp_path, monkeypatch, next_version, expected):
    monkeypatch.setenv("THEME_DIR", str(tmp_path))
    monkeypatch.setenv("THEME_RETRIES", "2")
    monkeypatch.setenv("TEST_ENV", "prod")
    monkeypatch.setenv("BROWSER_PROXY", "fixture")
    monkeypatch.setattr(daily, "now", lambda: daily.datetime.fromisoformat(DAY + "T13:00:00+03:00"))
    daily.persist(record(event()))
    contexts = [Mock() for _ in range(3)]
    browser = Mock()
    browser.new_context.side_effect = contexts
    monkeypatch.setattr(session, "probe", Mock(side_effect=[
        ("legacy", "dom"), (next_version, "dom"), ("legacy", "dom")]))
    selected = session.choose_context(browser, {"storage_state": "old"}, GPON, None)
    assert selected is contexts[expected - 1] and len(selected._theme_probes) == expected
    assert browser.new_context.call_count == expected
    assert all("storage_state" not in c.kwargs for c in browser.new_context.call_args_list)
    for c in contexts[:expected - 1]:
        c.close.assert_called_once()
    selected.close.assert_not_called()


def test_home_late_signal_and_conflict():
    context = SimpleNamespace()
    page = SimpleNamespace(context=context, _use_mts_online_locators=True)
    assert session.bind(page, HOME) == ("unknown", "dom_address_form")
    page._mts_console_site_version = "wordpress_new"
    assert session.bind(page, HOME) == ("wordpress_new", "console")
    another = SimpleNamespace(context=context, _console_site_version="wordpress_old")
    assert session.bind(another, HOME) == ("unknown", "conflict")


def test_no_marker_is_not_legacy():
    page = Mock()
    page.evaluate.return_value = False
    page.locator.return_value.count.return_value = 0
    assert session.gpon_signal(page) == ("unknown", "missing")
    page.evaluate.return_value = True
    assert session.gpon_signal(page) == ("Next", "localStorage")


def test_real_next_response_is_scoped_and_redacted(browser, monkeypatch, tmp_path):
    monkeypatch.setenv("THEME_DIR", str(tmp_path))
    monkeypatch.setenv("BUILD_NUMBER", "123")
    monkeypatch.setenv("TEST_ENV", "prod")
    ctx = browser.new_context(service_workers="block")
    ctx._theme_session, ctx._theme_probes = "fixture", []
    page = ctx.new_page()
    try:
        def intercept(route):
            if route.request.method == "POST":
                route.fulfill(status=201, json={"order_id": 987654321, "secret": "private-response"})
            else:
                route.fulfill(content_type="text/html", body="<body>fixture</body>")
        page.route("**/*", intercept)
        page.goto(daily.ROOTS[BEELINE])
        page._beeline_next = True
        driver = SimpleNamespace(SCOPE=BEELINE, REALLY_SUBMIT=True,
                                 SERVICE_MODE_ALL="all", normalize_service_mode=str)
        run = form_results.FormResults(driver, page, {"base_url": page.url, "_brand_scope": BEELINE})
        run.begin("checkaddress", "inline")
        run.order = form_results.OrderResponse(page)
        token = form_results._current.set(run)
        try:
            form_results.stage("confirmation")
            page.evaluate("async () => (await fetch('/api/orders',{method:'POST'})).json()")
            run.success()
            with pytest.raises(AssertionError, match="POST"):
                form_results.stage("confirmation")
        finally:
            form_results._current.reset(token)
        assert run.events[0]["order_response"] == {"posts": 1, "linked": True, "http": 201}
        run.order.start(("connection", None))
        assert not run.order.finish()["linked"]
        run.attach("passed")
        content = next(tmp_path.rglob("*.json")).read_text("utf8")
        assert "private-response" not in content and "987654321" not in content
    finally:
        ctx.close()


def test_conflict_invalidates_previous_urls_in_the_same_session():
    first = record(event())
    second = record(dict(event("unknown"), version_source="conflict"), url=daily.ROOTS[GPON] + "moskva")
    clean = dict(record(event("Next"), build=2), session="another")
    result = report(first, second, clean)
    assert result["confirmed"] == 1
    assert len(result["unknown"]) == 2
    assert report(record(event("Next", "undecided", status="not_applicable")))["not_applicable"]


@pytest.mark.parametrize("posts,finished,body,http", [
    (2, True, {"order_id": 42}, 201), (1, False, {"order_id": 42}, 200),
    (1, True, {"success": True}, 200), (1, True, {"order_id": 42}, 500),
    (1, True, {"order_id": 0}, 201), (1, True, {"order_id": 42, "success": False}, 200),
])
def test_unlinked_or_incomplete_response(posts, finished, body, http):
    listener = form_results.OrderResponse(Mock())
    listener.start(("connection", None))
    listener._request(Mock(method="POST", url="https://example.org/api/orders"))
    for _ in range(posts):
        req = Mock(method="POST", url=daily.ROOTS[BEELINE] + "api/orders")
        req.response.return_value = Mock(status=http, ok=http < 300)
        req.response.return_value.json.return_value = body
        listener._request(req)
        if finished:
            listener._finished(req)
    data = listener.finish()
    assert data["posts"] == posts and not data["linked"]
    if not finished:
        req.response.assert_not_called()


def capture_order(listener, form, body, *, redirect=False):
    listener.start((form, None))
    request = Mock(method="POST", url=f"https://{listener.host}/api/orders")
    response = request.response.return_value = Mock(status=201, ok=True, request=request)
    response.json.return_value = body
    listener._request(request)
    if redirect:
        listener._response(response)
        response.json.side_effect = AssertionError("Body unavailable after navigation")
    listener._finished(request)
    return listener.finish()


@pytest.mark.parametrize("body,reason", [
    ({"success": False, "beelineUuid": ORDER_UUID, "order_id": 12}, "unsuccessful"),
    ({"beelineUuid": ORDER_UUID}, "success_not_confirmed"),
    ({"success": "true", "beelineUuid": ORDER_UUID}, "success_not_confirmed"),
    ({"success": True, "uuid": ORDER_UUID}, "missing_identifier"),
    ({"success": True, "beelineUuid": None}, "invalid_beeline_uuid"),
    ({"success": True, "beelineUuid": "not-a-uuid"}, "invalid_beeline_uuid"),
    ({"success": True, "beelineUuid": "0" * 32}, "invalid_beeline_uuid"),
    ([], "invalid_body"),
])
def test_beeline_unconfirmed_order(body, reason):
    result = capture_order(form_results.OrderResponse(Mock()), "connection", body)
    assert result == dict(posts=1, http=201, linked=False, reason=reason)


@pytest.mark.parametrize("host,form", [
    ("online-beeline.ru", "connection"),
    ("mts-home-gpon.ru", "checkaddress"),
    ("beeline-internet.online", "undecided"),
])
def test_beeline_uuid_is_scoped(host, form):
    listener = form_results.OrderResponse(Mock(), host)
    result = capture_order(listener, form, {"success": True, "beelineUuid": ORDER_UUID})
    assert not result["linked"]


def test_beeline_order_survives_redirect_but_cannot_confirm_two_forms():
    listener = form_results.OrderResponse(Mock())
    body = dict(success=True, beelineUuid=ORDER_UUID, order_id=42)
    assert capture_order(listener, "checkaddress", body, redirect=True)["linked"]
    for duplicate in [dict(success=True, beelineUuid=ORDER_UUID.upper().replace("-", "")),
                      dict(order_id="42")]:
        result = capture_order(listener, "connection", duplicate)
        assert not result["linked"] and result["reason"] == "duplicate_identifier"
    fresh = capture_order(listener, "connection", dict(success=True, beelineUuid=OTHER_UUID))
    assert fresh == dict(posts=1, http=201, linked=True, source="beelineUuid")


def test_probe_blocks_post_and_does_not_run_a_form(browser, tmp_path):
    context = browser.new_context(service_workers="block", record_video_dir=str(tmp_path))
    seen = []

    def fixture(route):
        seen.append(route.request.method)
        route.fulfill(content_type="text/html", body="""
            <input class="checkaddress_address_street">
            <script>fetch('/api/orders',{method:'POST'}).catch(()=>{})</script>""")

    context.route("**/*", fixture)
    try:
        assert session.probe(context, GPON, lambda page: None) == ("legacy", "dom_legacy")
        assert seen and set(seen) == {"GET"}
        assert not context.pages
    finally:
        context.close()


@pytest.mark.parametrize("skip,duplicate", [(False, False), (False, True), (True, False)])
def test_brand_beeline_detect_and_capture(browser, monkeypatch, tmp_path, skip, duplicate):
    from scenarios import beeline
    monkeypatch.setenv("THEME_DIR", str(tmp_path))
    monkeypatch.setenv("TEST_ENV", "prod")
    monkeypatch.setenv("BUILD_NUMBER", "9")
    monkeypatch.setenv("THEME_RETRIES", "0")
    monkeypatch.setattr(beeline, "REALLY_SUBMIT", True)
    ctx = session.choose_context(browser, {"offline": True}, BEELINE, None)
    page = ctx.new_page()
    url = daily.ROOTS[BEELINE]
    posts = []

    def intercept(route):
        if route.request.method == "POST":
            posts.append(route.request.url)
            uuid = ORDER_UUID if len(posts) == 1 or duplicate else OTHER_UUID
            return route.fulfill(status=201, json={"success": True, "beelineUuid": uuid})
        return route.fulfill(content_type="text/html", body="<body>fixture</body>")

    ctx.route("**/*", intercept)
    cfg = build_site_configs_from_brand_scope(scope=BEELINE)[url]

    def detect(page, base_url, brand_run):
        assert brand_run and base_url == url
        if skip:
            pytest.skip("unavailable")
        page.goto(url)
        page._console_site_version = "Next"
        page._beeline_next = True

    def send(page, *args, **kwargs):
        form_results.stage("confirmation")
        page.evaluate("async () => (await fetch('/api/orders',{method:'POST'})).json()")
        form_results.event("confirmed", "submit")
        return 1, 0, ""

    def popup(page, *args, **kwargs):
        form_results.begin("connection", "connection_card#1")
        return (*send(page), {"connection"}, {"connection_card"})

    monkeypatch.setattr(beeline, "detect_beeline_internet_version", detect)
    monkeypatch.setattr(beeline, "goto_or_handle_step", Mock())
    monkeypatch.setattr(beeline, "close_overlays", Mock())
    monkeypatch.setattr(beeline, "process_checkaddress_form", send)
    monkeypatch.setattr(beeline, "process_all_popups", popup)
    try:
        if skip:
            with pytest.raises(pytest.skip.Exception):
                beeline.run_site_scenario(page, cfg)
        else:
            beeline.run_site_scenario(page, cfg)
        record_file, = tmp_path.rglob("*.json")
        data = json.loads(record_file.read_text("utf-8"))
        summary = daily.summarize([data], data["day"], "prod")
        assert posts == ([] if skip else [url + "api/orders"] * 2)
        if skip:
            assert summary["unknown"][0]["status"] == "incomplete"
        else:
            assert summary["confirmed"] == 2
            assert summary["beeline_pending"] == (["connection"] if duplicate else [])
            linked = {e["form"]: e["order_response"] for e in data["attempts"] if "order_response" in e}
            assert set(linked) == {"checkaddress", "connection"}
            confirmed = dict(posts=1, http=201, linked=True, source="beelineUuid")
            repeated = dict(posts=1, http=201, linked=False, reason="duplicate_identifier")
            assert linked["checkaddress"] == confirmed
            assert linked["connection"] == (repeated if duplicate else confirmed)
            assert all(uuid not in json.dumps([data, summary]) for uuid in (ORDER_UUID, OTHER_UUID))
    finally:
        ctx.close()


@pytest.mark.parametrize("enabled", [True, False])
def test_summary_respects_notification_switch(tmp_path, monkeypatch, enabled):
    import notify_from_allure as notify

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("THEME_DIR", str(tmp_path))
    monkeypatch.setattr(notify, "NOTIFY_MODE", "run")
    monkeypatch.setattr(notify, "ALERT_SUMMARY_ENABLED", enabled)
    monkeypatch.setattr(notify, "load_previous_state", lambda: {})
    monkeypatch.setattr(notify, "save_current_state", Mock())
    monkeypatch.setattr(notify, "load_alert_events", lambda: [])
    monkeypatch.setattr(notify, "collect_results", lambda _: (1, []))
    daily.write_json(tmp_path / "artifacts/theme-coverage/daily.json", report(record(event())))
    assert notify.main() == 0
    message = notify.OUT_MESSAGE_FILE.read_text("utf-8")
    assert ("1/41" in message) == enabled
    assert ("Покрытие неполное" in message) == enabled
