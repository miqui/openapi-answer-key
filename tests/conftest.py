"""Shared fixtures: the artifacts generated from both specs."""

import pytest

from answer_key.generate import generate
from answer_key.spec import Spec


@pytest.fixture(scope="session")
def good():
    return generate(Spec("specs/flights.good.yaml"), expose_deprecated=True)


@pytest.fixture(scope="session")
def weak():
    return generate(Spec("specs/flights.weak.yaml"), expose_deprecated=True)


@pytest.fixture
def anyio_backend():
    return "asyncio"
