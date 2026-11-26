"""QuizBuzz round state machine."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Sequence

from .buzz_hid import BuzzEvent
from .questions import Question


class Phase(Enum):
    LOBBY = auto()
    WAIT_BUZZ = auto()
    WAIT_ANSWER = auto()
    REVEAL = auto()
    FINAL = auto()


@dataclass
class RoundResult:
    controller: int | None
    answer: int | None
    correct: bool
    timed_out: bool = False


@dataclass
class GameState:
    questions: list[Question]
    num_players: int = 4
    buzz_timeout_s: float = 20.0
    answer_timeout_s: float = 8.0
    reveal_seconds: float = 3.5
    points_correct: int = 1000

    phase: Phase = Phase.LOBBY
    index: int = 0
    scores: list[int] = field(default_factory=list)
    locked_player: int | None = None
    last_result: RoundResult | None = None
    phase_deadline: float | None = None
    message: str = ""

    def __post_init__(self) -> None:
        if not self.scores:
            self.scores = [0] * self.num_players

    @property
    def current(self) -> Question | None:
        if 0 <= self.index < len(self.questions):
            return self.questions[self.index]
        return None

    @property
    def total(self) -> int:
        return len(self.questions)

    @property
    def question_number(self) -> int:
        return min(self.index + 1, self.total)

    def start(self, now: float) -> None:
        self.index = 0
        self.scores = [0] * self.num_players
        self.last_result = None
        self._begin_question(now)

    def _begin_question(self, now: float) -> None:
        if self.index >= len(self.questions):
            self.phase = Phase.FINAL
            self.locked_player = None
            self.phase_deadline = None
            self.message = "Final scores"
            return
        self.phase = Phase.WAIT_BUZZ
        self.locked_player = None
        self.last_result = None
        self.phase_deadline = now + self.buzz_timeout_s
        self.message = "Buzz in!"

    def handle_events(self, events: Sequence[BuzzEvent], now: float) -> None:
        if self.phase == Phase.LOBBY:
            if any(e.kind == "buzz" for e in events):
                self.start(now)
            return

        if self.phase == Phase.FINAL:
            if any(e.kind == "buzz" for e in events):
                self.start(now)
            return

        if self.phase == Phase.WAIT_BUZZ:
            for e in events:
                if e.kind == "buzz" and 0 <= e.controller < self.num_players:
                    self.locked_player = e.controller
                    self.phase = Phase.WAIT_ANSWER
                    self.phase_deadline = now + self.answer_timeout_s
                    self.message = f"Player {e.controller + 1} — answer!"
                    return
            return

        if self.phase == Phase.WAIT_ANSWER:
            if self.locked_player is None:
                return
            for e in events:
                if e.kind == "answer" and e.controller == self.locked_player and e.answer is not None:
                    self._resolve_answer(e.controller, e.answer, now, timed_out=False)
                    return

    def tick(self, now: float) -> None:
        if self.phase_deadline is None:
            return
        if now < self.phase_deadline:
            return

        if self.phase == Phase.WAIT_BUZZ:
            self.last_result = RoundResult(None, None, False, timed_out=True)
            self.phase = Phase.REVEAL
            self.phase_deadline = now + self.reveal_seconds
            self.message = "Time's up!"
        elif self.phase == Phase.WAIT_ANSWER:
            self._resolve_answer(self.locked_player, None, now, timed_out=True)
        elif self.phase == Phase.REVEAL:
            self.index += 1
            self._begin_question(now)

    def _resolve_answer(
        self,
        controller: int | None,
        answer: int | None,
        now: float,
        *,
        timed_out: bool,
    ) -> None:
        q = self.current
        correct = bool(q and answer is not None and answer == q.correct)
        if correct and controller is not None:
            self.scores[controller] += self.points_correct
        self.last_result = RoundResult(controller, answer, correct, timed_out=timed_out)
        self.phase = Phase.REVEAL
        self.phase_deadline = now + self.reveal_seconds
        if timed_out:
            self.message = "Too slow!"
        elif correct:
            self.message = "Correct!"
        else:
            self.message = "Wrong!"

    def time_left(self, now: float) -> float | None:
        if self.phase_deadline is None:
            return None
        return max(0.0, self.phase_deadline - now)

    def led_states(self, now: float, *, blink_hz: float = 2.0) -> tuple[bool, bool, bool, bool]:
        """Desired handset LED pattern for the current phase.

        WAIT_BUZZ: all four LEDs blink together (invite to buzz).
        WAIT_ANSWER / REVEAL after a lock-in: only the presser's LED stays on.
        Otherwise: all off.
        """
        if self.phase == Phase.WAIT_BUZZ:
            on = int(now * blink_hz * 2) % 2 == 0
            return (on, on, on, on)

        locked: int | None = None
        if self.phase == Phase.WAIT_ANSWER:
            locked = self.locked_player
        elif self.phase == Phase.REVEAL and self.last_result is not None:
            locked = self.last_result.controller

        leds = [False, False, False, False]
        if locked is not None and 0 <= locked < 4:
            leds[locked] = True
        return (leds[0], leds[1], leds[2], leds[3])
