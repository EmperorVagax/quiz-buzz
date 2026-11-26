"""Load JSON question packs."""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from pathlib import Path

# choices[0]=blue, [1]=orange, [2]=green, [3]=yellow
COLOR_ORDER = ("blue", "orange", "green", "yellow")


@dataclass(frozen=True)
class Question:
    question: str
    choices: tuple[str, str, str, str]
    correct: int  # 0–3

    def correct_color(self) -> str:
        return COLOR_ORDER[self.correct]

    def correct_text(self) -> str:
        return self.choices[self.correct]


def default_pack_path() -> Path:
    return Path(__file__).resolve().parent.parent / "data" / "questions.json"


def load_questions(path: Path | None = None, *, shuffle: bool = True) -> list[Question]:
    pack = path or default_pack_path()
    raw = json.loads(pack.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError(f"Question pack must be a JSON list: {pack}")

    questions: list[Question] = []
    for i, item in enumerate(raw):
        try:
            choices = item["choices"]
            correct = int(item["correct"])
            if len(choices) != 4:
                raise ValueError("choices must have length 4")
            if correct not in (0, 1, 2, 3):
                raise ValueError("correct must be 0–3")
            questions.append(
                Question(
                    question=str(item["question"]).strip(),
                    choices=tuple(str(c) for c in choices),  # type: ignore[arg-type]
                    correct=correct,
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Invalid question at index {i} in {pack}: {exc}") from exc

    if not questions:
        raise ValueError(f"No questions in {pack}")
    if shuffle:
        random.shuffle(questions)
    return questions
