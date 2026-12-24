from landing_checks.runtime import apply_blocking_profile, collect, run_case
from ui_checks.config import phones


def pytest_generate_tests(metafunc):
    scope = metafunc.config.getoption("--brand-scope")
    collect(metafunc, phones(scope))
