"""Snarky host lines for question reveals (uses player call names)."""

from __future__ import annotations

import random
from typing import Sequence

# Praise when someone got it right (~half the pool).
CORRECT_TAUNTS: tuple[str, ...] = (
    "{name} answered correctly, finally!",
    "Look at that — {name} actually knew one.",
    "{name} lands it. Don't get used to the applause.",
    "Correct! {name} must have cheated… or opened a book.",
    "{name} nails it. The rest of you can take notes.",
    "Miracle alert: {name} got it right.",
    "{name} scores. Try not to faint from the shock.",
    "Yes, {name}, that was the answer. You're welcome.",
    "{name} wins this round. Humble yourselves accordingly.",
    "{name} is correct — someone buy them a drink, carefully.",
)

# Roast wrong / clueless players.
WRONG_TAUNTS: tuple[str, ...] = (
    "{name} once again has no idea what they're doing.",
    "And {name} confidently picks nonsense. Iconic.",
    "{name}, that wasn't even close. Sit down.",
    "Somewhere, a quiz book is crying because of {name}.",
    "{name} voted with their elbows again.",
    "Wrong! {name} brought vibes, not knowledge.",
    "{name} is auditioning for 'most lost contestant'.",
    "Please clap politely while {name} recovers from that answer.",
    "{name} treated that question like a riddle from another planet.",
    "{name} — bold choice, terrible outcome.",
)

# Nobody scored / empty board.
EVERYONE_MISSED: tuple[str, ...] = (
    "Nobody got it. This group is a national treasure of wrong.",
    "Collective failure. I'm almost impressed.",
    "Zero correct. The pitiful silence says enough.",
    "And the award for synchronized incorrectness goes to… all of you.",
)


def format_banter(template: str, name: str) -> str:
    return template.format(name=name)


def pick_reveal_line(
    *,
    correct_names: Sequence[str],
    wrong_names: Sequence[str],
    timed_out_empty: bool,
    rng: random.Random | None = None,
) -> str:
    """Pick one snarky host line for the reveal."""
    r = rng or random.Random()
    if timed_out_empty:
        return r.choice(
            (
                "Time's up and nobody even tried. Brave.",
                "The clock won. You didn't.",
                "Silence and wrong answers — a classic combo.",
            )
        )

    if correct_names and wrong_names:
        if r.random() < 0.55:
            return format_banter(r.choice(CORRECT_TAUNTS), r.choice(list(correct_names)))
        return format_banter(r.choice(WRONG_TAUNTS), r.choice(list(wrong_names)))

    if correct_names:
        return format_banter(r.choice(CORRECT_TAUNTS), r.choice(list(correct_names)))

    if wrong_names:
        return format_banter(r.choice(WRONG_TAUNTS), r.choice(list(wrong_names)))

    return r.choice(EVERYONE_MISSED)
