"""Opt-in performance benchmarks for the pure-Python 3.8 diff engine."""

import random
from typing import Tuple

import pytest

from plugin.core.diff_engine import DiffOptions, compute_diff


def _generate_pair(line_count: int, seed: int = 42, edit_rate: float = 0.02) -> Tuple[str, str]:
    rng = random.Random(seed)
    left_lines = [
        f"def fn_{i}(x): return x * {i % 97} + {rng.randint(0, 999)}" for i in range(line_count)
    ]
    right_lines = list(left_lines)
    edits = max(1, int(line_count * edit_rate))
    for _ in range(edits):
        idx = rng.randrange(line_count)
        right_lines[idx] = f"def fn_{idx}(x): return x * {(idx + 1) % 97} + {rng.randint(0, 999)}"
    return "\n".join(left_lines) + "\n", "\n".join(right_lines) + "\n"


@pytest.mark.benchmark
@pytest.mark.parametrize("line_count", [1000, 10000, 50000])
def test_diff_engine_benchmark(line_count: int) -> None:
    left, right = _generate_pair(line_count, seed=100 + line_count)
    opts = DiffOptions(max_computation_time_ms=0)
    result = compute_diff(left, right, opts)
    assert result.left_line_count == line_count
    assert result.right_line_count == line_count
    assert len(result.hunks) > 0
