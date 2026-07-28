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


@pytest.fixture
def init_logging(tmp_path):
    """logging.basicConfig is a no-op once the root has handlers, and pytest
    attaches its own capture handler after fixture setup -- so the root has to
    be cleared at call time, not here, and pytest's handlers put back after.
    """
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level

    def run(level, console_level=None):
        root.handlers = []
        monitor.init_logging(level, str(tmp_path / "out.log"), console_level)

    yield run

    for handler in root.handlers:
        handler.close()
    root.handlers, root.level = saved_handlers, saved_level


def levels_of(kind):
    ##FileHandler subclasses StreamHandler, so exclude it when asking for the
    ##console handler specifically.
    return [h.level for h in logging.getLogger().handlers
            if isinstance(h, kind) and (kind is logging.FileHandler
                                        or not isinstance(h, logging.FileHandler))]


def test_a_verbose_console_is_not_swallowed_by_a_quiet_file(init_logging):
    """LOG_LEVEL=WARNING with LOG_LEVEL_CONSOLE=DEBUG must still print DEBUG.

    The root logger filters before any handler runs, so leaving it at the file
    level discarded the records the console had explicitly asked for.
    """
    init_logging(logging.WARNING, logging.DEBUG)

    assert logging.getLogger().level == logging.DEBUG
    assert levels_of(logging.FileHandler) == [logging.WARNING]
    assert levels_of(logging.StreamHandler) == [logging.DEBUG]


def test_a_verbose_file_still_keeps_the_console_quiet(init_logging):
    init_logging(logging.DEBUG, logging.WARNING)

    assert logging.getLogger().level == logging.DEBUG
    assert levels_of(logging.FileHandler) == [logging.DEBUG]
    assert levels_of(logging.StreamHandler) == [logging.WARNING]


def test_threshold_is_set_even_when_basic_config_no_ops(tmp_path):
    """basicConfig does nothing once the root has handlers, so the levels must
    be applied directly -- and a handler we did not create must be left alone."""
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    foreign = logging.NullHandler()
    foreign.setLevel(logging.CRITICAL)
    root.handlers = [foreign]
    try:
        monitor.init_logging(logging.WARNING, str(tmp_path / "out.log"), logging.DEBUG)

        assert root.level == logging.DEBUG
        assert foreign.level == logging.CRITICAL
        assert levels_of(logging.StreamHandler) == [logging.DEBUG]
    finally:
        for handler in root.handlers:
            if handler is not foreign:
                handler.close()
        root.handlers, root.level = saved_handlers, saved_level


@pytest.mark.parametrize("level,expected_console", [
    (logging.DEBUG, logging.INFO),
    (logging.INFO, logging.INFO),
    (logging.WARNING, logging.WARNING),
    (logging.CRITICAL, logging.CRITICAL),
])
def test_default_console_floors_at_info(init_logging, level, expected_console):
    """--debug fills the file without flooding the console; quieter is respected."""
    init_logging(level)

    assert levels_of(logging.FileHandler) == [level]
    assert levels_of(logging.StreamHandler) == [expected_console]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
