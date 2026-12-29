"""Property-based tests for settings validation invariants."""

from typing import Any, Dict

import pytest
from hypothesis import given
from hypothesis import strategies as st

from plugin.core.session_state import (
    DEFAULT_SETTINGS_DICT,
    VALID_SCOPE_OVERRIDE_KEYS,
    Settings,
    validate_settings,
)

_RAW_VALUES = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-100000, max_value=200000),
    st.floats(allow_nan=True, allow_infinity=True),
    st.text(max_size=20),
    st.lists(st.integers(), max_size=3),
    st.dictionaries(
        st.text(max_size=15),
        st.one_of(st.text(max_size=20), st.integers()),
        max_size=5,
    ),
)

_RAW_SETTINGS = st.dictionaries(
    st.sampled_from(list(DEFAULT_SETTINGS_DICT.keys()) + ["unknown_setting"]),
    _RAW_VALUES,
    max_size=15,
)


@pytest.mark.property
@given(raw=_RAW_SETTINGS)
def test_validate_settings_never_raises_and_preserves_invariants(raw: Dict[str, Any]) -> None:
    settings, warnings = validate_settings(raw)
    assert isinstance(settings, Settings)
    assert isinstance(warnings, list)
    assert all(isinstance(w, str) for w in warnings)

    assert 4 <= settings.scroll_poll_active_ms <= 32
    assert 50 <= settings.live_diff_debounce_ms <= 1000
    assert settings.max_alignment_gaps >= 0
    assert settings.max_computation_time_ms >= 0
    assert settings.max_intraline_line_length >= 0
    assert settings.max_intraline_tokens >= 0
    assert settings.large_file_line_threshold >= 1000
    assert settings.large_file_size_mb >= 1
    assert settings.unchanged_context_lines >= 0
    assert settings.unchanged_min_hidden_lines >= 1
    assert settings.unchanged_expand_step >= 1

    assert settings.word_wrap in ("inherit", True, False)
    assert settings.gutter_icons in ("bars", "symbols", "none")
    assert settings.intraline_style in ("auto", "fill", "underline", "outline", "off")
    assert settings.ignore_whitespace in ("off", "trim", "all")
    assert settings.inline_hunk_actions in ("active", "all", "off")

    for k, v in settings.scope_overrides.items():
        assert k in VALID_SCOPE_OVERRIDE_KEYS
        assert isinstance(v, str)
        assert v.strip() != ""
