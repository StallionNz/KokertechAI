"""Regression tests for Gate 9's silent-catch classifier.

Gate 9 (``scripts/assert_no_new_silent_catches.py``) only fails on *new* silent
handlers, so a regression in the classifier -- the thing that decides what
counts as silent -- would go unnoticed. A catch-all handler that merely returns
a default used to be excused as a "fallback", which is how a broad
``except Exception: return None`` could swallow every failure and still pass.
"""
import ast
import importlib.util
from pathlib import Path

_GATE_PATH = (
    Path(__file__).resolve().parent.parent
    / "scripts"
    / "assert_no_new_silent_catches.py"
)
_spec = importlib.util.spec_from_file_location("silent_catch_gate", _GATE_PATH)
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)


def _handler(src):
    module = ast.parse(src)
    return module.body[0].handlers[0]


def test_catch_all_returning_a_default_is_not_a_fallback():
    handler = _handler("try:\n    f()\nexcept Exception:\n    return None\n")
    assert not gate.is_fallback(handler)


def test_bare_handler_returning_a_default_is_not_a_fallback():
    handler = _handler("try:\n    f()\nexcept:\n    return {}\n")
    assert not gate.is_fallback(handler)


def test_tuple_containing_exception_is_not_a_fallback():
    handler = _handler(
        "try:\n    f()\nexcept (OSError, Exception):\n    return None\n"
    )
    assert not gate.is_fallback(handler)


def test_specific_handler_returning_a_default_is_a_fallback():
    handler = _handler("try:\n    f()\nexcept FileNotFoundError:\n    return None\n")
    assert gate.is_fallback(handler)


def test_specific_handler_that_only_logs_is_treated_as_handled():
    handler = _handler(
        "try:\n    f()\nexcept OSError as e:\n    log.warning('x: %s', e)\n"
    )
    assert gate.is_logged(handler.body)
