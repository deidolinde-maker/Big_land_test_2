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
from validation.config import RULES, cases
from ui_checks.config import phones
from ui_checks.reference import snapshot


def plan(suite, group):
    if suite == "validation":
        if group == "registry":
            from validation.registry import registry_cases
            for scope in available_brand_scopes():
                yield scope, "validation/suite/test_registry.py", registry_cases(scope)
            return
        if group == "beeline-ab":
            from validation.beeline_ab import ab_cases
            yield "beeline", "validation/ab/test_beeline_ab.py", ab_cases()
            return
        selected = [c for key in RULES for c in cases(key)]
        if group in ("negative", "user"):
            selected = [c for c in selected if c.action in ("missing", "partial")]
        yield "beeline", "validation/tests", selected
        return
    if group in ("all", "phones"):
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
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    allowed = ("negative", "user", "beeline-ab", "registry") if args.suite == "validation" else ("phones",)
    if args.group not in ("all", *allowed):
        parser.error("Unsupported group for this suite")
    if os.environ.get("LANDING_ENV") != "prod":
        parser.error("LANDING_ENV=prod required for the registered URLs")
    runs = list(plan(args.suite, args.group))
    errors = []
    args.output.mkdir(parents=True, exist_ok=False)
    with TemporaryDirectory() as private:
        env = dict(os.environ)
        if args.suite == "ui_checks":
            source = Path(private) / "sheet.json"
            source.write_text(json.dumps(snapshot(phones())), encoding="utf-8")
            env["LANDING_SNAPSHOT"] = str(source)
        for scope, target, selected in runs:
            if not selected:
                errors.append(f"{scope}/{target}: пустая группа")
                continue
            folder = args.output / f"{scope}-{Path(target).stem}"
            folder.mkdir()
            xml = folder / "junit.xml"
            cmd = [sys.executable, "-m", "pytest", target, "--browser=chromium",
                   "--brand-scope=" + scope, "--timeout=100", "--tb=no", "-q",
                   "--junitxml=" + str(xml), "--alluredir=" + str(folder / "allure")]
            if args.group in ("negative", "user"):
                cmd.extend(["-k", " or ".join(case.id for case in selected)])
            if args.group == "registry":
                cmd.append("--registry-validation")
            if args.group in ("registry", "beeline-ab"):
                cmd[cmd.index("--timeout=100")] = f"--timeout={60 * args.ab_attempts + 90}"
                cmd.extend(["--ab-attempts", str(args.ab_attempts)])
            if args.group in ("user", "beeline-ab", "registry"):
                cmd.append("--user-flow")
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
    return int(bool(errors) or not runs)


if __name__ == "__main__":
    sys.exit(main())
