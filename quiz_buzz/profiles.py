"""Player call names and buzz-sound options for the profile setup screen."""

from __future__ import annotations

import random
from dataclasses import dataclass
from pathlib import Path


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


@dataclass(frozen=True)
class BuzzSound:
    """Selectable answer-confirm SFX (unique per player)."""

    id: str
    label: str
    filename: str

    def path(self, root: Path | None = None) -> Path:
        base = root or default_buzz_sounds_dir()
        return base / self.filename


def default_buzz_sounds_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "data" / "buzz_sounds"


# Four packs from data/buzz_sounds/ — no Silent.
BUZZ_SOUNDS: tuple[BuzzSound, ...] = (
    BuzzSound("doorbell", "Doorbell", "doorbell.mp3"),
    BuzzSound("raspberry", "Raspberry", "raspberry.mp3"),
    BuzzSound("correct_chime", "Correct Chime", "correct-chime.mp3"),
    BuzzSound("uh_oh", "Uh-Oh", "uh-oh.mp3"),
)


def buzz_sound_labels() -> tuple[str, ...]:
    return tuple(s.label for s in BUZZ_SOUNDS)


def shuffled_call_names(*, rng: random.Random | None = None) -> list[str]:
    """Return the ten call names in a fresh random order for a match."""
    names = list(CALL_NAMES)
    (rng or random.Random()).shuffle(names)
    return names
