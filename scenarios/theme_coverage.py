"""03.3 — daily evidence for the eight desktop landing URLs. No database or POST calls."""
from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

MSK = timezone(timedelta(hours=3))
GPON = "mts_gpon_ab"
HOME = "mts_home_online_ab"
BEELINE = "beeline"
ROOTS = {
    GPON: "https://mts-home-gpon.ru/",
    HOME: "https://mts-home-online.ru/",
    BEELINE: "https://beeline-internet.online/",
}
PATHS = {
    GPON: ("", "moskva", "sankt-peterburg", "samara"),
    HOME: ("", "moskva", "vladimir"),
    BEELINE: ("",),
}
VERSIONS = {GPON: ("legacy", "Next"), HOME: ("wordpress_old", "wordpress_new"),
            BEELINE: ("WordPress", "Next")}


def now():
    return datetime.now(MSK)


def target(scope, url):
    return scope in ROOTS and url in {ROOTS[scope] + path for path in PATHS[scope]}


def applicable(scope, version):
    # None means no UI choice was made. A comment in Adviser is not a service selection.
    if version not in VERSIONS[scope]:
        return []
    choices = ("В квартиру", "В частный дом") if version in ("legacy", "WordPress") else (None,)
    keys = [("checkaddress", None)] + [("connection", choice) for choice in choices]
    if scope == GPON and version == "legacy":
        keys.append(("undecided", None))
    return keys


def matrix():
    return {(scope, ROOTS[scope] + path, version, form, service): []
            for scope in ROOTS for path in PATHS[scope] for version in VERSIONS[scope]
            for form, service in applicable(scope, version)}


def day_dir(day, environment):
    if environment not in {"prod", "stage"}:
        raise ValueError("Explicit TEST_ENV=prod or stage required for theme coverage")
    datetime.strptime(day, "%Y-%m-%d")
    return Path(os.environ["THEME_DIR"]) / environment / day


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    f = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    try:
        with f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)


def persist(data):
    """One small, atomic snapshot per build and URL. Retain no raw URL queries, text or contact data."""
    if not os.getenv("THEME_DIR"):
        return
    scope, url = data["scope"], data["url"]
    if not target(scope, url) or not re.fullmatch(r"[1-9]\d*", data["build"]):
        raise ValueError("Invalid brand build identity")
    page = PATHS[scope].index(urlsplit(url).path.lstrip("/"))
    for day in {event["at"][:10] for event in data["attempts"]} or {data["started_at"][:10]}:
        items = []
        for event in data["attempts"]:
            if event["at"][:10] != day:
                continue
            item = {k: event[k] for k in ("at", "form", "service", "entry", "version", "version_source",
                                          "locator_mode", "stage", "status", "attempt", "required")}
            if item["service"] not in (None, "В квартиру", "В частный дом"):
                item["service"] = "other"
            if "order_response" in event:
                item["order_response"] = event["order_response"]
            items.append(item)
        record = {k: data[k] for k in ("scope", "job", "build", "environment", "session", "url",
                                       "case_id", "status", "probes", "started_at")}
        record.update(day=day, attempts=items)
        write_json(day_dir(day, data["environment"]) / scope / f"{data['build']}-{page}.json", record)


def read_records(day, environment):
    for path in sorted(day_dir(day, environment).glob("*/*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        if (record["day"], record["environment"]) != (day, environment):
            raise ValueError(f"Wrong day or environment in {path.name}")
        yield record


def summarize(records, day, environment):
    buckets = matrix()
    unknown, unmatched, excluded, sources = [], [], [], []
    current = [r for r in records if (r["day"], r["environment"]) == (day, environment)
               and target(r["scope"], r["url"])]
    conflicts = {r["session"] for r in current for event in r["attempts"]
                 if event.get("version_source") == "conflict"}
    for record in current:
        scope, url = record["scope"], record["url"]
        sources.append({k: v for k, v in record.items() if k != "attempts"})
        for event in record["attempts"]:
            point = dict(event, job=record["job"], build=record["build"], session=record["session"], url=url)
            key = (scope, url, event["version"], event["form"], event["service"])
            if record["session"] in conflicts:
                point.update(version="unknown", version_source="conflict")
            if point["version"] not in VERSIONS[scope]:
                unknown.append(point)
            elif event["status"] == "not_applicable":
                excluded.append(point)
            elif key in buckets:
                buckets[key].append(point)
            else:
                # A failure before service selection cannot be assigned to either Place.
                unmatched.append(point)
    rows = []
    for (scope, url, version, form, service), history in buckets.items():
        history.sort(key=lambda e: (e["at"], int(e["build"])))
        confirmed = [e for e in history if e["status"] == "confirmed"]
        failed = [e for e in history if e["status"] in ("failed", "return_failed")]
        status = "unseen"
        if confirmed:
            status = "confirmed"
        elif failed:
            status = "failed"
        elif history:
            status = "incomplete"
        row = dict(scope=scope, url=url, version=version, form=form, service=service, status=status,
                   failures=len(failed), history=history,
                   last_status=history[-1]["status"] if history else "unseen")
        if scope == BEELINE and version == "Next":
            # A UI confirmation alone is insufficient for CL-013.
            row["order_response_confirmed"] = any(
                e.get("order_response", {}).get("linked") is True for e in confirmed)
        rows.append(row)
    pairs = {(r["url"], r["version"]) for r in rows}
    complete = sum(all(r["status"] == "confirmed" for r in rows
                       if (r["url"], r["version"]) == pair) for pair in pairs)
    pending = [r["form"] for r in rows if r.get("order_response_confirmed") is False]
    outstanding = sum(r["last_status"] in ("failed", "return_failed") for r in rows)
    return dict(day=day, environment=environment, expected=len(rows), pairs=len(pairs),
                complete_pairs=complete, confirmed=sum(r["status"] == "confirmed" for r in rows),
                failures=sum(r["failures"] for r in rows) + sum(
                    e["status"] in ("failed", "return_failed") for e in unknown + unmatched),
                rows=rows, sources=sources, unknown=unknown, unmatched=unmatched,
                not_applicable=excluded, outstanding=outstanding,
                beeline_pending=pending, ui_complete=complete == len(pairs),
                complete=complete == len(pairs) and not pending and not outstanding)


def preferred_version(scope, report):
    """Prefer an underrepresented branch. Never run another form to obtain it."""
    scores = {}
    for version in VERSIONS[scope]:
        rows = [row for row in report["rows"] if row["scope"] == scope and row["version"] == version]
        scores[version] = sum(r["status"] == "confirmed" for r in rows) / len(rows)
    if len(set(scores.values())) == 1:
        return None
    return min(scores, key=scores.get)


def summary_text(report):
    lines = [f"Темы за {report['day']} МСК · {report['environment'].upper()}",
             f"URL × тема: {report['complete_pairs']}/{report['pairs']} · "
             f"Формы и услуги: {report['confirmed']}/{report['expected']}"]
    for scope in ROOTS:
        counts = []
        for version in VERSIONS[scope]:
            rows = [r for r in report["rows"] if r["scope"] == scope and r["version"] == version]
            counts.append(f"{version} {sum(r['status'] == 'confirmed' for r in rows)}/{len(rows)}")
        lines.append(urlsplit(ROOTS[scope]).hostname + " · " + ", ".join(counts))
    lines.append(f"Неизвестная тема: {len(report['unknown'])} · Ошибки за день: {report['failures']}")
    if report["outstanding"]:
        lines.append(f"Последняя попытка с ошибкой у {report['outstanding']} сочетаний")
    if report["beeline_pending"]:
        lines.append("Beeline Next · нет привязки заказа: " + ", ".join(report["beeline_pending"]))
    if not report["complete"]:
        lines.append("Покрытие неполное")
    return "\n".join(lines)


def publish():
    day, env = now().date().isoformat(), os.environ["TEST_ENV"]
    report = summarize(read_records(day, env), day, env)
    output = Path("artifacts/theme-coverage")
    write_json(output / "daily.json", report)
    lines = [summary_text(report)]
    for row in report["rows"]:
        if row["status"] != "confirmed" or row["last_status"] in ("failed", "return_failed"):
            lines.append(" · ".join(filter(None, [row[k] for k in ("url", "version", "form", "service", "last_status")])))
    (output / "daily.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(lines[0])
    return report


if __name__ == "__main__":
    publish()
