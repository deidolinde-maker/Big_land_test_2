from contextlib import redirect_stdout
from html import escape
from io import StringIO
import os

from notification_transport import send_telegram_alert


def message(env):
    status = env["CHECK_RESULT"]
    full_group = {"validation": "registry", "ui_checks": "phones"}.get(env.get("CHECK_SUITE"))
    if status == "SUCCESS" and env.get("LAST_FAILED") == "true" and env["CHECK_GROUP"] == full_group:
        status = "Восстановлено"
    return (f"{escape(env['JOB_NAME'])} · {escape(env['CHECK_GROUP'])} · {status}\n"
            f"<a href=\"{escape(env['BUILD_URL'])}\">Сборка {escape(env['BUILD_NUMBER'])}</a>")


if __name__ == "__main__":
    with redirect_stdout(StringIO()):
        sent = send_telegram_alert(message(os.environ), alert_type="tech")
    if not sent:
        raise SystemExit("Уведомление не доставлено")
