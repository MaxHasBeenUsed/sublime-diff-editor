"""Shared pytest configuration and Hypothesis profiles."""

import os

try:
    from hypothesis import settings as hypothesis_settings

    hypothesis_settings.register_profile("default", max_examples=50, deadline=None)
    hypothesis_settings.register_profile("ci", max_examples=200, derandomize=True, deadline=None)
    hypothesis_settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "default"))
except ImportError:
    pass
