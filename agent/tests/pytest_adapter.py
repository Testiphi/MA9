"""Run function-based pytest suites when discovered by the unittest release runner."""
import unittest


def pytest_suite(path):
    def load_tests(loader, tests, pattern):
        def run():
            import pytest

            status = pytest.main([path, "-q", "--tb=short"])
            if status != pytest.ExitCode.OK:
                raise AssertionError(f"{path} failed with pytest exit code {status}")

        return unittest.TestSuite([unittest.FunctionTestCase(run, description=path)])

    return load_tests
