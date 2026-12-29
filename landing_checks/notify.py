"""One Telegram summary per landing job, using only this build's Allure results."""
from collections import Counter, defaultdict
from contextlib import redirect_stdout
from html import escape
from io import StringIO
import json
import os
from pathlib import Path
import re

from notification_transport import send_telegram_alert
from notify_from_allure import (ERROR_MENTION, MAX_MESSAGE_LEN, append_report_links,
                                format_single_error_block, summary_header)


SUITES = {
    "validation": ("валидации форм", "registry"),
    "ui_checks": ("телефонов и коллтрекинга", "phones"),
}
STEPS = {"street": "Несуществующая улица", "house": "Несуществующий дом",
         "phone": "Неполный номер телефона", "region": "Смена региона",
         "layout": "Номер вёрстки", "tracking": "Коллтрекинг и ссылка tel",
         "navigation": "Открытие лендинга", "version": "Выбор версии"}


def read_json(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def details(path, result, case):
    # Never forward statusDetails, stack traces, form data or unregistered URLs.
    for item in result.get("attachments") or []:
        source = item.get("source", "")
        if item.get("name") == "result" and re.fullmatch(r"[\w-]+\.json", source):
            data = read_json(path.with_name(source))
            if data.get("case_id") == case.id:
                return data
    return {}


def describe(data):
    if data.get("layout_status") == "mismatch":
        return "Исходный номер не совпал с эталоном"
    for row in data.get("observed") or []:
        if row.get("clickable") is False:
            block = "футере" if row.get("block") == "footer" else "шапке"
            return f"Ссылка на телефон в {block} недоступна для клика"
        if row.get("consistent") is False:
            return "Видимый номер не совпал со ссылкой tel"
    if data.get("phone_before_blur", {}).get("retained") is False:
        return "Маска изменила номер при вводе"
    if data.get("phone_after_blur", {}).get("retained") is False:
        return "После ввода маска изменила номер"
    reason = data.get("reason", "")
    # Only short, controlled validation messages. Raw exception text stays in Allure.
    if re.fullmatch(r"[А-ЯЁ][А-Яа-яЁё ,.-]{1,145}", reason):
        return reason
    if reason == "TimeoutError":
        return "Истекло время ожидания"
    return "Подробности в Allure"


def collect(env):
    from landing_checks.run import plan

    expected = {case.id: case for _, _, cases in plan(env["CHECK_SUITE"], env["CHECK_GROUP"])
                for case in cases}
    statuses, issues = {}, defaultdict(list)
    invalid = 0
    # The combined/ directory contains the same files a second time.
    for path in sorted(Path(env["REPORT_ROOT"]).glob("*/allure/*-result.json")):
        result = read_json(path)
        case_id = next((p["value"].strip("'\"") for p in result.get("parameters", [])
                        if p.get("name") == "case_id"), "")
        case = expected.get(case_id)
        status = result.get("status")
        if not case or case_id in statuses or status not in ("passed", "failed", "broken", "skipped"):
            invalid += 1
            continue
        statuses[case_id] = status
        if status != "passed":
            data = details(path, result, case)
            step = STEPS.get(data.get("stage")) or STEPS.get(case.field) or "Проверка телефона"
            version = data.get("actual_version")
            if version not in ("WordPress", "Next", "MTS Next", "RTK Next", "WP Address"):
                version = ""
            kind = "skip" if status == "skipped" else "error"
            site = case.url.removeprefix("https://").rstrip("/")
            issues[kind, site, version, describe(data)].append(step)
    counts = Counter(statuses.values())
    counts.update(missing=len(expected) - len(statuses), invalid=invalid)
    return counts, issues


def message(env):
    subject, full_group = SUITES[env["CHECK_SUITE"]]
    try:
        counts, issues = collect(env)
    except Exception:
        # A broken setup or unreadable report must still produce a safe build alert.
        counts, issues = Counter(), {}
    failed = counts["failed"] + counts["broken"]
    skipped = counts["skipped"]
    no_results = not (counts["passed"] or failed or skipped)
    incomplete = no_results or any((skipped, counts["missing"], counts["invalid"]))
    error = env["CHECK_RESULT"] != "SUCCESS" or failed > 0 or incomplete
    scope = f"{escape(env['JOB_NAME'])} · {escape(env['CHECK_GROUP'])} · №{escape(env['BUILD_NUMBER'])}"
    lines = summary_header(subject, scope, error)
    if error:
        lines.insert(0, ERROR_MENTION)
    sites = {site for kind, site, _, _ in issues if kind == "error"}
    if no_results:
        lines.append("⚠️ Нет результатов тестов. Проверьте журнал сборки Jenkins.")
    else:
        lines.extend([f"🌐 Лендингов с ошибками: {len(sites)}",
                      f"✔️ Успешных: {counts['passed']}", f"❌ Ошибок: {failed}",
                      f"⏭️ Пропущено: {skipped}"])
    if incomplete:
        lines.append("⚠️ Неполное покрытие")
        if skipped and len(issues) > 8:
            reasons = Counter()
            for (kind, _, _, reason), steps in issues.items():
                if kind == "skip":
                    reasons[reason] += len(steps)
            for reason, count in reasons.most_common(3):
                lines.append(f"• {reason} — {count}")
        if counts["missing"]:
            lines.append(f"Нет результата для проверок: {counts['missing']}")
        if counts["invalid"]:
            lines.append(f"Некорректных или повторных результатов: {counts['invalid']}")
    elif error and not failed:
        lines.append("❌ Ошибка сборки Jenkins. Проверьте журнал сборки.")
    elif not error and env.get("LAST_FAILED") == "true" and env["CHECK_GROUP"] == full_group:
        lines.extend(["", "✅ Ошибка устранена", "Восстановлено полное покрытие. Все проверки прошли."])

    links = []
    url = env["BUILD_URL"]
    append_report_links(links, run_url=escape(url), allure_url=escape(url.rstrip("/") + "/allure/"))
    footer = "\n".join(links)
    # Keep complete blocks, the mention and both links even during a mass failure.
    blocks = sorted(issues, key=lambda key: (key[0], -len(issues[key]), key[1:]))
    for index, key in enumerate(blocks):
        kind, site, version, reason = key
        step = ", ".join(dict.fromkeys(issues[key]))
        if version:
            step += f" ({version})"
        if kind == "error":
            block = format_single_error_block(escape(site), step, [{"message": reason}])
        else:
            block = f"⏭️ Проверка пропущена\n🌐 Лендинг: {escape(site)}\n🧩 Шаг: {step}\n📌 Детали: {reason}"
        if index >= 8 or len("\n".join(lines)) + len(block) + len(footer) + 100 > MAX_MESSAGE_LEN:
            lines.extend(["", f"Ещё групп в Allure: {len(blocks) - index}"])
            break
        lines.extend(["", block])
    return "\n".join([*lines, footer])


if __name__ == "__main__":
    with redirect_stdout(StringIO()):
        sent = send_telegram_alert(message(os.environ), alert_type="summary")
    if not sent:
        raise SystemExit("Уведомление не доставлено")
