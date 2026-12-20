"""Utilities for generating valid seeded synthetic observations."""


def jittered_train_delay(base_delay, rng):
    """Apply the backtest's bounded jitter without creating negative delays."""
    if isinstance(base_delay, bool) or not isinstance(base_delay, (int, float)):
        raise ValueError("base delay must be numeric")
    if base_delay < 0:
        raise ValueError("base delay cannot be negative")
    return max(0.0, float(base_delay) + rng.uniform(-1.0, 2.0))
