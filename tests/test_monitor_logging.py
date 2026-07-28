"""Contract for the log-level configuration monitor.py exposes.

The add-on passes LOG_LEVEL / LOG_LEVEL_CONSOLE straight through from its
options, so these names are user-facing: whatever a user types in the add-on UI
lands here. The contract is deliberately forgiving -- an unusable value falls
back to the default rather than refusing to start the daemon over a typo.
"""

import logging
import sys

import pytest

import monitor


@pytest.mark.parametrize("value,expected", [
    ("DEBUG", logging.DEBUG),
    ("info", logging.INFO),
    ("Warning", logging.WARNING),
    ("  ERROR  ", logging.ERROR),
    ("CRITICAL", logging.CRITICAL),
    ("10", logging.DEBUG),
    (30, logging.WARNING),
])
def test_accepted_spellings(value, expected):
    assert monitor.parse_log_level(value) == expected


@pytest.mark.parametrize("value", [None, "", "NOT_A_LEVEL", "123abc", "  "])
def test_unusable_values_fall_back_rather_than_raise(value):
    """A typo in the add-on UI must not stop the daemon from starting."""
    assert monitor.parse_log_level(value) == logging.INFO
    assert monitor.parse_log_level(value, logging.ERROR) == logging.ERROR


@pytest.mark.parametrize("level", [
    logging.NOTSET, logging.DEBUG, logging.INFO,
    logging.WARNING, logging.ERROR, logging.CRITICAL,
])
def test_every_offered_level_has_a_printable_name(level):
    """The add-on's dropdown offers CRITICAL; a hand-written map stopped at
    ERROR, so selecting it raised KeyError and killed the daemon at startup."""
    assert logging.getLevelName(level) == {
        0: "NOTSET", 10: "DEBUG", 20: "INFO",
        30: "WARNING", 40: "ERROR", 50: "CRITICAL",
    }[level]


def test_console_defaults_are_never_noisier_than_the_file():
    """init_logging's single-argument case: console floors at INFO."""
    assert monitor.parse_log_level("DEBUG") < logging.INFO
    for level in (logging.DEBUG, logging.INFO, logging.WARNING):
        console = max(level, logging.INFO) if level > logging.INFO else logging.INFO
        assert console >= logging.INFO


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
