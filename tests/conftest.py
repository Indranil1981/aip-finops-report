"""Shared pytest fixtures. All test data is generated in code (tests/factories.py), never read from data files."""

import pytest

import _paths  # noqa: F401  (makes api/ and tests/ importable)
import factories
from chargeback.config import Rules


@pytest.fixture
def demo_rules() -> Rules:
    """The real rules (api/rules.json) plus the test-only second use case's mappings."""
    return Rules.load(factories.demo_rules_file())


@pytest.fixture
def demo_usage() -> dict:
    """Measured usage for the sample export's shared resources."""
    return factories.demo_usage()


@pytest.fixture
def sample_export(tmp_path):
    """A full month (November 2026) of sample export, one use case, in a temporary folder."""
    factories.write(tmp_path, "2026-11", 30)
    return tmp_path


def pytest_generate_tests(metafunc):
    """A test that takes a `scenario` argument runs once for every combination in factories.SCENARIO_AXES."""
    if "scenario" in metafunc.fixturenames:
        cases = factories.scenarios()
        metafunc.parametrize("scenario", cases, ids=[c["id"] for c in cases])
