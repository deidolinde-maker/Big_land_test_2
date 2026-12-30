"""Run one selected suite, retaining evidence across all brand scopes."""
import argparse
from tempfile import TemporaryDirectory
import json
import os
from pathlib import Path
import subprocess
import sys
from xml.etree import ElementTree as ET

from config.brand_scope import available_brand_scopes
from ui_checks.config import phones
from ui_checks.reference import snapshot


def plan(suite, group):
    if suite == "validation":
        if group in ("registry", "all"):
            from validation.registry import registry_cases
            for scope in available_brand_scopes():
                yield scope, "validation/suite/test_registry.py", registry_cases(scope)
            return
        if group == "beeline-ab":
            from validation.beeline_ab import ab_cases
            yield "beeline", "validation/ab/test_beeline_ab.py", ab_cases()
        return
    if suite == "ui_checks" and group in ("all", "phones"):
        for scope in available_brand_scopes():
            yield scope, "ui_checks/tests/test_phone_links.py", phones(scope)


def coverage(xml, expected):
    seen = []
    for test in ET.parse(xml).iter("testcase"):
        if test.find("skipped") is not None or test.find("error") is not None:
            return False
        name = test.get("name", "")
        suffix = "-chromium]"
        if not name.endswith(suffix):
            return False
        seen.append(name.partition("[")[2][:-len(suffix)])
    return bool(expected) and len(set(expected)) == len(expected) and sorted(seen) == sorted(expected)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("suite", choices=("validation", "ui_checks"))
    parser.add_argument("--group", default="all")
    parser.add_argument("--ab-attempts", type=int, choices=range(1, 13), default=6)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--list", action="store_true", help="Показать план без сетевых запросов")
    args = parser.parse_args()
    groups = {"validation": ("registry", "beeline-ab"), "ui_checks": ("phones",)}
    if args.group == "all":
        args.group = groups[args.suite][0]
    if args.group not in groups[args.suite]:
        parser.error("Допустимые группы: " + ", ".join(groups[args.suite]))
    runs = list(plan(args.suite, args.group))
    selected_cases = [case for _, _, batch in runs for case in batch]
    if not runs or any(not batch for _, _, batch in runs):
        parser.error("Пустая группа проверок")
    keys = {(c.url.rstrip("/"), c.profile, c.action, c.field) for c in selected_cases}
    if len(keys) != len(selected_cases) or len({c.id for c in selected_cases}) != len(selected_cases):
        parser.error("Повтор проверки в плане")
    if args.list:
        for scope, _, batch in runs:
            for case in batch:
                print(scope, case.url, case.profile, case.action, case.field)
        print(f"{args.group}: {len({c.url for c in selected_cases})} URL, {len(selected_cases)} проверок")
        return 0
    if not args.output or os.environ.get("LANDING_ENV") != "prod":
        parser.error("Для запуска требуются --output и LANDING_ENV=prod")
    errors = []
    args.output.mkdir(parents=True, exist_ok=False)
    with TemporaryDirectory() as private:
        env = dict(os.environ)
        if args.suite == "ui_checks":
            source = Path(private) / "sheet.json"
            source.write_text(json.dumps(snapshot(selected_cases)), encoding="utf-8")
            env["LANDING_SNAPSHOT"] = str(source)
        for scope, target, selected in runs:
            folder = args.output / f"{scope}-{Path(target).stem}"
            folder.mkdir()
            xml = folder / "junit.xml"
            timeout = 60 * args.ab_attempts + 90 if args.suite == "validation" else 100
            cmd = [sys.executable, "-m", "pytest", target, "--browser=chromium",
                   "--brand-scope=" + scope, f"--timeout={timeout}", "--tb=no", "-q",
                   "--junitxml=" + str(xml), "--alluredir=" + str(folder / "allure")]
            if args.suite == "validation":
                if args.group == "registry":
                    cmd.append("--registry-validation")
                cmd.extend(["--ab-attempts", str(args.ab_attempts), "--user-flow"])
            status = subprocess.run(cmd, env=env).returncode
            try:
                complete = coverage(xml, [case.id for case in selected])
            except (OSError, ET.ParseError):
                complete = False
            if len(list((folder / "allure").glob("*-result.json"))) != len(selected):
                complete = False
            if not complete:
                errors.append(f"{scope}/{target}: неполное покрытие")
            elif status:
                errors.append(f"{scope}/{target}: есть ошибки")
    for error in errors:
        print(error)
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
