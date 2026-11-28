"""QuizBuzz round state machine — simultaneous vote (first of eventual multi-mode)."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Sequence

from .buzz_hid import BuzzEvent
from .questions import Question


class Phase(Enum):
    LOBBY = auto()
    WAIT_VOTE = auto()
    REVEAL = auto()
    FINAL = auto()


@dataclass
class RoundResult:
    """Outcome of one simultaneous-vote question."""

    votes: list[int | None]  # per player: choice index or None
    correct_players: list[int]
    timed_out: bool = False

    @property
    def any_correct(self) -> bool:
        return bool(self.correct_players)

    @property
    def any_votes(self) -> bool:
        return any(v is not None for v in self.votes)


@dataclass
class GameState:
    questions: list[Question]
    num_players: int = 4
    vote_timeout_s: float = 15.0
    reveal_seconds: float = 3.5
    points_correct: int = 1

    phase: Phase = Phase.LOBBY
    index: int = 0
    scores: list[int] = field(default_factory=list)
    votes: list[int | None] = field(default_factory=list)
    last_result: RoundResult | None = None
    phase_deadline: float | None = None
    message: str = ""

    def __post_init__(self) -> None:
        if not self.scores:
            self.scores = [0] * self.num_players
        if not self.votes:
            self.votes = [None] * self.num_players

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

    def has_voted(self, player: int) -> bool:
        return 0 <= player < self.num_players and self.votes[player] is not None

    def votes_cast(self) -> int:
        return sum(1 for v in self.votes if v is not None)

    def all_voted(self) -> bool:
        return self.votes_cast() >= self.num_players

    def start(self, now: float) -> None:
        self.index = 0
        self.scores = [0] * self.num_players
        self.last_result = None
        self._begin_question(now)

    def _begin_question(self, now: float) -> None:
        if self.index >= len(self.questions):
            self.phase = Phase.FINAL
            self.votes = [None] * self.num_players
            self.phase_deadline = None
            self.message = "Final scores"
            return
        self.phase = Phase.WAIT_VOTE
        self.votes = [None] * self.num_players
        self.last_result = None
        self.phase_deadline = now + self.vote_timeout_s
        self.message = "Everyone vote!"

    def handle_events(self, events: Sequence[BuzzEvent], now: float) -> None:
        if self.phase == Phase.LOBBY:
            if any(e.kind == "buzz" for e in events):
                self.start(now)
            return

        if self.phase == Phase.FINAL:
            if any(e.kind == "buzz" for e in events):
                self.start(now)
            return

        if self.phase != Phase.WAIT_VOTE:
            return

        for e in events:
            if e.kind != "answer" or e.answer is None:
                continue
            if not (0 <= e.controller < self.num_players):
                continue
            if self.votes[e.controller] is not None:
                continue  # first vote locks
            if e.answer not in (0, 1, 2, 3):
                continue
            self.votes[e.controller] = e.answer
            cast = self.votes_cast()
            self.message = f"Voted {cast}/{self.num_players}"
            if self.all_voted():
                self._resolve_votes(now, timed_out=False)
                return

    def tick(self, now: float) -> None:
        if self.phase_deadline is None:
            return
        if now < self.phase_deadline:
            return

        if self.phase == Phase.WAIT_VOTE:
            self._resolve_votes(now, timed_out=True)
        elif self.phase == Phase.REVEAL:
            self.index += 1
            self._begin_question(now)

    def _resolve_votes(self, now: float, *, timed_out: bool) -> None:
        q = self.current
        correct_players: list[int] = []
        if q is not None:
            for i, vote in enumerate(self.votes):
                if vote is not None and vote == q.correct:
                    correct_players.append(i)
                    self.scores[i] += self.points_correct

        self.last_result = RoundResult(
            votes=list(self.votes),
            correct_players=correct_players,
            timed_out=timed_out,
        )
        self.phase = Phase.REVEAL
        self.phase_deadline = now + self.reveal_seconds
        n = len(correct_players)
        if n == 0:
            self.message = "Time's up!" if timed_out and not self.last_result.any_votes else "No one correct"
        elif n == 1:
            self.message = f"P{correct_players[0] + 1} correct!"
        else:
            self.message = f"{n} correct!"

    def time_left(self, now: float) -> float | None:
        if self.phase_deadline is None:
            return None
        return max(0.0, self.phase_deadline - now)

    def led_states(self, now: float, *, blink_hz: float = 2.0) -> tuple[bool, bool, bool, bool]:
        """LEDs during vote: blink until voted, then solid. Reveal: correct voters solid."""
        if self.phase == Phase.WAIT_VOTE:
            blink_on = int(now * blink_hz * 2) % 2 == 0
            return tuple(
                True if self.has_voted(i) else blink_on for i in range(4)
            )  # type: ignore[return-value]

        if self.phase == Phase.REVEAL and self.last_result is not None:
            correct = set(self.last_result.correct_players)
            return tuple(i in correct for i in range(4))  # type: ignore[return-value]

        return (False, False, False, False)
