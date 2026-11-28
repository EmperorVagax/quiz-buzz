"""QuizBuzz round state machine — menu, join, then simultaneous vote."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Sequence

from .buzz_hid import BuzzEvent
from .questions import Question

# Answer color indices (also used for menu nav)
BLUE = 0  # menu: right
ORANGE = 1  # menu: left

MENU_EXIT = 0
MENU_PLAY = 1
MENU_LABELS = ("Exit", "Play")


class Phase(Enum):
    MENU = auto()
    JOIN = auto()
    WAIT_VOTE = auto()
    REVEAL = auto()
    FINAL = auto()


@dataclass
class RoundResult:
    """Outcome of one simultaneous-vote question."""

    votes: list[int | None]  # per seat: choice index or None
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
    max_seats: int = 4
    vote_timeout_s: float = 15.0
    join_timeout_s: float = 5.0
    reveal_seconds: float = 3.5
    points_correct: int = 1

    phase: Phase = Phase.MENU
    index: int = 0
    scores: list[int] = field(default_factory=list)
    votes: list[int | None] = field(default_factory=list)
    joined: list[bool] = field(default_factory=list)
    menu_index: int = MENU_PLAY
    last_result: RoundResult | None = None
    phase_deadline: float | None = None
    message: str = ""
    request_quit: bool = False

    def __post_init__(self) -> None:
        n = self.max_seats
        if not self.scores:
            self.scores = [0] * n
        if not self.votes:
            self.votes = [None] * n
        if not self.joined:
            self.joined = [False] * n
        self.message = "Orange ←  → Blue · Red select"

    # --- participants -------------------------------------------------

    def is_joined(self, player: int) -> bool:
        return 0 <= player < self.max_seats and self.joined[player]

    def participants(self) -> list[int]:
        return [i for i in range(self.max_seats) if self.joined[i]]

    def participant_count(self) -> int:
        return sum(1 for j in self.joined if j)

    # --- questions / scores -------------------------------------------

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
        return self.is_joined(player) and self.votes[player] is not None

    def votes_cast(self) -> int:
        return sum(1 for i in self.participants() if self.votes[i] is not None)

    def all_voted(self) -> bool:
        parts = self.participants()
        return bool(parts) and all(self.votes[i] is not None for i in parts)

    # --- phase transitions --------------------------------------------

    def enter_menu(self) -> None:
        self.phase = Phase.MENU
        self.menu_index = MENU_PLAY
        self.joined = [False] * self.max_seats
        self.votes = [None] * self.max_seats
        self.last_result = None
        self.phase_deadline = None
        self.message = "Orange ←  → Blue · Red select"

    def begin_join(self, now: float) -> None:
        self.phase = Phase.JOIN
        self.joined = [False] * self.max_seats
        self.votes = [None] * self.max_seats
        self.last_result = None
        self.phase_deadline = now + self.join_timeout_s
        self.message = "Press RED to join!"

    def start_match(self, now: float) -> None:
        """Begin a match with whoever is in `joined` (at least one)."""
        if self.participant_count() == 0:
            self.enter_menu()
            return
        self.index = 0
        self.scores = [0] * self.max_seats
        self.last_result = None
        self._begin_question(now)

    def _begin_question(self, now: float) -> None:
        if self.index >= len(self.questions):
            self.phase = Phase.FINAL
            self.votes = [None] * self.max_seats
            self.phase_deadline = None
            self.message = "Final scores · Red → menu"
            return
        self.phase = Phase.WAIT_VOTE
        self.votes = [None] * self.max_seats
        self.last_result = None
        self.phase_deadline = now + self.vote_timeout_s
        n = self.participant_count()
        self.message = f"Vote! ({n} player{'s' if n != 1 else ''})"

    # --- input --------------------------------------------------------

    def handle_events(self, events: Sequence[BuzzEvent], now: float) -> None:
        if self.phase == Phase.MENU:
            self._handle_menu(events, now)
            return

        if self.phase == Phase.JOIN:
            for e in events:
                if e.kind == "buzz" and 0 <= e.controller < self.max_seats:
                    self.joined[e.controller] = True
                    self.message = f"Joined {self.participant_count()}/{self.max_seats}"
            return

        if self.phase == Phase.FINAL:
            if any(e.kind == "buzz" for e in events):
                self.enter_menu()
            return

        if self.phase != Phase.WAIT_VOTE:
            return

        for e in events:
            if e.kind != "answer" or e.answer is None:
                continue
            if not self.is_joined(e.controller):
                continue
            if self.votes[e.controller] is not None:
                continue
            if e.answer not in (0, 1, 2, 3):
                continue
            self.votes[e.controller] = e.answer
            self.message = f"Voted {self.votes_cast()}/{self.participant_count()}"
            if self.all_voted():
                self._resolve_votes(now, timed_out=False)
                return

    def _handle_menu(self, events: Sequence[BuzzEvent], now: float) -> None:
        for e in events:
            if e.kind == "answer" and e.answer == ORANGE:
                self.menu_index = max(0, self.menu_index - 1)
            elif e.kind == "answer" and e.answer == BLUE:
                self.menu_index = min(len(MENU_LABELS) - 1, self.menu_index + 1)
            elif e.kind == "buzz":
                if self.menu_index == MENU_EXIT:
                    self.request_quit = True
                    self.message = "Bye!"
                elif self.menu_index == MENU_PLAY:
                    self.begin_join(now)

    def tick(self, now: float) -> None:
        if self.phase_deadline is None:
            return
        if now < self.phase_deadline:
            return

        if self.phase == Phase.JOIN:
            if self.participant_count() == 0:
                self.enter_menu()
                self.message = "Nobody joined"
            else:
                self.start_match(now)
        elif self.phase == Phase.WAIT_VOTE:
            self._resolve_votes(now, timed_out=True)
        elif self.phase == Phase.REVEAL:
            self.index += 1
            self._begin_question(now)

    def _resolve_votes(self, now: float, *, timed_out: bool) -> None:
        q = self.current
        correct_players: list[int] = []
        if q is not None:
            for i in self.participants():
                vote = self.votes[i]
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
        blink_on = int(now * blink_hz * 2) % 2 == 0

        if self.phase == Phase.MENU:
            return (blink_on, blink_on, blink_on, blink_on)

        if self.phase == Phase.JOIN:
            return tuple(
                True if self.joined[i] else blink_on for i in range(self.max_seats)
            )  # type: ignore[return-value]

        if self.phase == Phase.WAIT_VOTE:
            leds = []
            for i in range(self.max_seats):
                if not self.joined[i]:
                    leds.append(False)
                elif self.has_voted(i):
                    leds.append(True)
                else:
                    leds.append(blink_on)
            return (leds[0], leds[1], leds[2], leds[3])

        if self.phase == Phase.REVEAL and self.last_result is not None:
            correct = set(self.last_result.correct_players)
            return tuple(i in correct for i in range(self.max_seats))  # type: ignore[return-value]

        return (False, False, False, False)
