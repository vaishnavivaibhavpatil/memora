import logging

import pytest

from memora.logging_config import configure_logging


def test_configure_logging_accepts_valid_level() -> None:
    logger = configure_logging("DEBUG")
    assert logger.name == "memora"
    assert logging.getLogger().level == logging.DEBUG


def test_configure_logging_rejects_invalid_level() -> None:
    with pytest.raises(ValueError, match="Invalid log level"):
        configure_logging("LOUD")
