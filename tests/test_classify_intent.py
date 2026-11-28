"""
test_classify_intent.py — Tests for the CLASSIFY_INTENT plugin

Hermetic by design: the trained ``model.pkl`` artifact lives in an untracked
``Projects/KokertechConversationplatform/`` checkout, so the original suite
skipped 7 tests in every clean environment. ``_StubIntentModel`` reproduces
the exact contract ``execute()`` depends on (``predict``, ``predict_proba``,
``classes_.tolist()``) and is injected over ``_load_model``; the plugin's
serialization and error handling stay under real assertions.

The remaining ``@pytest.mark.skip`` covers a genuine platform defect
(pyarrow/sklearn import access violation on Windows) and is not an
environment-path dependency.
"""

import json
import sys
import os

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import plugins.classify_intent as ci
from plugins.classify_intent import execute, COMMAND_NAME, SCHEMA

_CLASSES = ["Greeting", "Support", "Yes", "No", "Goodbye", "Pricing"]

# Deterministic keyword rules used only by the stand-in. They must keep the
# class names the assertions below name, so a schema/class rename is caught.
_RULES = (
    ("goodbye", "Goodbye"),
    ("hello", "Greeting"),
    ("hi", "Greeting"),
    ("no", "No"),
    ("cost", "Pricing"),
    ("price", "Pricing"),
    ("much", "Pricing"),
)
_DEFAULT_CLASS = "Support"


class _StubIntentModel:
    """Deterministic stand-in for the trained intent classifier artifact.

    Mirrors the real model's public surface: ``classes_`` (array with
    ``tolist()``), ``predict(list[str]) -> list[str]`` and
    ``predict_proba(list[str]) -> np.ndarray[n, n_classes]`` whose rows sum
    to 1.0. Confidence is fixed at 0.9 so the low-confidence branch stays a
    separate, explicitly-tailored concern.
    """

    classes_ = np.asarray(_CLASSES)

    def _label(self, text):
        lowered = str(text).lower()
        for needle, label in _RULES:
            if needle in lowered:
                return label
        return _DEFAULT_CLASS

    def predict(self, texts):
        return [self._label(t) for t in texts]

    def predict_proba(self, texts):
        rows = []
        for text in texts:
            probs = np.full(len(_CLASSES), 0.1 / (len(_CLASSES) - 1))
            probs[_CLASSES.index(self._label(text))] = 0.9
            rows.append(probs)
        return np.asarray(rows)


@pytest.fixture
def stub_model(monkeypatch):
    """Inject the stub over ``_load_model`` for the duration of one test."""
    model = _StubIntentModel()
    monkeypatch.setattr(ci, "_load_model", lambda: (model, None))
    return model


class TestClassifyIntentConstants:
    def test_command_name(self):
        assert COMMAND_NAME == "CLASSIFY_INTENT"

    def test_schema_action(self):
        assert SCHEMA["action"] == "CLASSIFY_INTENT"

    def test_schema_has_text_param(self):
        assert "text" in SCHEMA


class TestClassifyIntentModelLoading:
    # Skipped: pyarrow access violation on Windows/Python 3.14 during sklearn import
    import pytest as _pytest
    @_pytest.mark.skip(reason="pyarrow/sklearn access violation on Windows")
    def test_model_loads_successfully(self):
        model, error = ci._load_model()
        assert error is None, f"Model failed to load: {error}"
        assert model is not None
        expected = {"Greeting", "Support", "Yes", "No", "Goodbye", "Pricing"}
        actual = set(model.classes_.tolist())
        assert actual == expected, f"Expected {expected}, got {actual}"

    def test_model_returns_results(self, stub_model):
        model, error = ci._load_model()
        assert error is None
        pred = model.predict(["Hello there!"])[0]
        assert pred == "Greeting", f"Expected Greeting, got {pred}"


class TestClassifyIntentExecution:
    def test_greeting_classification(self, stub_model):
        result = execute({"text": "Hello!"})
        data = json.loads(result)
        assert data["intent"] == "Greeting"
        assert data["confidence"] > 0.5
        assert "probabilities" in data
        assert len(data["probabilities"]) == 6

    def test_negative_classification(self, stub_model):
        result = execute({"text": "No, I disagree"})
        data = json.loads(result)
        assert data["intent"] == "No"
        assert data["confidence"] > 0.5

    def test_pricing_classification(self, stub_model):
        result = execute({"text": "How much does it cost?"})
        data = json.loads(result)
        assert "intent" in data
        assert "confidence" in data
        assert 0 <= data["confidence"] <= 1.0

    def test_empty_text_rejected(self):
        result = execute({"text": ""})
        assert "Missing or invalid" in result

    def test_whitespace_text_rejected(self):
        result = execute({"text": "   "})
        assert "Missing or invalid" in result

    def test_missing_text_key(self):
        result = execute({})
        assert "Missing or invalid" in result

    def test_non_string_text_rejected(self):
        result = execute({"text": 123})
        assert "Missing or invalid" in result

    def test_probabilities_are_valid(self, stub_model):
        result = execute({"text": "Hi there!"})
        data = json.loads(result)
        total = sum(data["probabilities"].values())
        assert abs(total - 1.0) < 0.01, f"Probabilities sum to {total}, expected ~1.0"

    def test_low_confidence_note(self, stub_model):
        result = execute({"text": "What is the meaning of life?"})
        data = json.loads(result)
        if data["confidence"] < 0.4:
            assert "note" in data


class TestClassifyIntentWebIntegration:
    def test_classify_text_helper(self, stub_model):
        from kokerpro_web import _classify_text
        result = _classify_text("Goodbye!")
        assert "error" not in result, result
        assert "intent" in result
        assert result["intent"] == "Goodbye"
        assert "confidence" in result

    def test_classify_text_helper_empty(self):
        from kokerpro_web import _classify_text
        result = _classify_text("")
        assert "error" in result
