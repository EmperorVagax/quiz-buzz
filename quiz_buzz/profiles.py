"""Player call names and buzz-sound options for the profile setup screen."""

from __future__ import annotations

import random

# Ten call names players can browse with orange/blue.
CALL_NAMES: tuple[str, ...] = (
    "Thunderclap",
    "Sir Buzzalot",
    "Metal Moose",
    "Quizzer Queen",
    "Captain Chaos",
    "Neon Ninja",
    "Pit Prophet",
    "Answer Avalanche",
    "Buzz Bandit",
    "Stage Stomper",
)

# Only Silent for now — more packs later.
BUZZ_SOUNDS: tuple[str, ...] = ("Silent",)


def shuffled_call_names(*, rng: random.Random | None = None) -> list[str]:
    """Return the ten call names in a fresh random order for a match."""
    names = list(CALL_NAMES)
    (rng or random.Random()).shuffle(names)
    return names
