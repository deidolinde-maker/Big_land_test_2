from landing_checks.runtime import apply_blocking_profile, collect, run_case
from validation.config import cases


def pytest_addoption(parser):
    parser.addoption("--registry-validation", action="store_true", default=False)
    parser.addoption("--ab-attempts", type=int, choices=range(1, 13), default=None)
    parser.addoption("--user-flow", action="store_true", default=False,
                     help="Real browser interaction with the registered test number")


def pytest_generate_tests(metafunc):
    if metafunc.function.__name__ == "test_registry":
        from validation.registry import registry_cases
        scope = metafunc.config.getoption("--brand-scope")
        if not scope or not metafunc.config.getoption("--registry-validation"):
            metafunc.parametrize("case_id", [])
            return
        collect(metafunc, registry_cases(scope))
        return
    if metafunc.function.__name__ == "test_beeline_ab":
        from validation.beeline_ab import ab_cases
        collect(metafunc, ab_cases())
        return
    collect(metafunc, cases(metafunc.function.__name__[5:]))
