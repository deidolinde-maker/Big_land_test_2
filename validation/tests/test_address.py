from validation.flow import execute


def test_address(case_id, run_case):
    execute("address", case_id, run_case)
