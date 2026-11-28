"""QuizBuzz round state machine — menu, join, profile, then simultaneous vote."""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Sequence

from .banter import pick_reveal_line
from .buzz_hid import BuzzEvent
from .profiles import BUZZ_SOUNDS, CALL_NAMES, BuzzSound, shuffled_call_names
from .questions import Question

# Answer color indices (also used for menu nav + profile browsing)
BLUE = 0  # menu: right · profile: next call name
ORANGE = 1  # menu: left · profile: previous call name
GREEN = 2  # profile: previous buzz sound
YELLOW = 3  # profile: next buzz sound

MENU_EXIT = 0
MENU_PLAY = 1
MENU_LABELS = ("Exit", "Play")


class Phase(Enum):
    MENU = auto()
    JOIN = auto()
    PROFILE = auto()
    WAIT_VOTE = auto()
    SPIN = auto()  # casino flash before locking the correct answer
    REVEAL = auto()
    FINAL = auto()


@dataclass
class PlayerProfile:
    """Per-seat customization chosen on the split profile screen."""

    call_name_index: int = 0
    buzz_sound_index: int = 0
    ready: bool = False

    def call_name(self, names: Sequence[str]) -> str:
        if not names:
            return "Player"
        return names[self.call_name_index % len(names)]

    def buzz_pack(self) -> BuzzSound:
        return BUZZ_SOUNDS[self.buzz_sound_index % len(BUZZ_SOUNDS)]

    def buzz_sound(self) -> str:
        return self.buzz_pack().label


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
    spin_seconds: float = 3.0
    reveal_seconds: float = 2.5  # minimum board hold after spin
    reveal_max_seconds: float = 16.0  # cap while waiting for TTS banter
    points_correct: int = 1

    phase: Phase = Phase.MENU
    index: int = 0
    scores: list[int] = field(default_factory=list)
    votes: list[int | None] = field(default_factory=list)
    joined: list[bool] = field(default_factory=list)
    profiles: list[PlayerProfile] = field(default_factory=list)
    call_name_choices: list[str] = field(default_factory=list)
    menu_index: int = MENU_PLAY
    last_result: RoundResult | None = None
    phase_deadline: float | None = None
    message: str = ""
    request_quit: bool = False
    pending_sfx: list[str] = field(default_factory=list)  # BuzzSound.id queue
    spin_highlight: int | None = None
    reveal_line: str = ""
    _spin_started_at: float | None = field(default=None, repr=False)
    _spin_plan: list[tuple[float, int]] = field(default_factory=list, repr=False)
    _spin_plan_index: int = field(default=0, repr=False)
    _spin_rng: random.Random = field(default_factory=random.Random, repr=False)
    _reveal_started_at: float | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        n = self.max_seats
        if not self.scores:
            self.scores = [0] * n
        if not self.votes:
            self.votes = [None] * n
        if not self.joined:
            self.joined = [False] * n
        if not self.profiles:
            self.profiles = [PlayerProfile() for _ in range(n)]
        if not self.call_name_choices:
            self.call_name_choices = list(CALL_NAMES)
        self.message = "Orange ←  → Blue · Red select"

    # --- participants -------------------------------------------------

    def is_joined(self, player: int) -> bool:
        return 0 <= player < self.max_seats and self.joined[player]

    def participants(self) -> list[int]:
        return [i for i in range(self.max_seats) if self.joined[i]]

    def participant_count(self) -> int:
        return sum(1 for j in self.joined if j)

    def display_name(self, player: int) -> str:
        if not (0 <= player < self.max_seats):
            return f"P{player + 1}"
        if self.is_joined(player) and self.call_name_choices:
            return self.profiles[player].call_name(self.call_name_choices)
        return f"P{player + 1}"

    def is_ready(self, player: int) -> bool:
        return self.is_joined(player) and self.profiles[player].ready

    def all_ready(self) -> bool:
        parts = self.participants()
        return bool(parts) and all(self.profiles[i].ready for i in parts)

    def ready_count(self) -> int:
        return sum(1 for i in self.participants() if self.profiles[i].ready)

    def taken_call_name_indices(self, *, except_seat: int) -> set[int]:
        taken: set[int] = set()
        for i in self.participants():
            if i == except_seat:
                continue
            taken.add(self.profiles[i].call_name_index)
        return taken

    def taken_buzz_indices(self, *, except_seat: int) -> set[int]:
        taken: set[int] = set()
        for i in self.participants():
            if i == except_seat:
                continue
            taken.add(self.profiles[i].buzz_sound_index)
        return taken

    def _step_unique_index(
        self,
        current: int,
        delta: int,
        count: int,
        taken: set[int],
    ) -> int:
        """Move by delta, skipping indices claimed by other players."""
        if count <= 0:
            return 0
        idx = current
        for _ in range(count):
            idx = (idx + delta) % count
            if idx not in taken:
                return idx
        return current

    def drain_sfx(self) -> list[str]:
        out = list(self.pending_sfx)
        self.pending_sfx.clear()
        return out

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
        self.profiles = [PlayerProfile() for _ in range(self.max_seats)]
        self.call_name_choices = list(CALL_NAMES)
        self.last_result = None
        self.phase_deadline = None
        self.pending_sfx.clear()
        self.spin_highlight = None
        self.reveal_line = ""
        self._spin_started_at = None
        self._spin_plan = []
        self._spin_plan_index = 0
        self._reveal_started_at = None
        self.message = "Orange ←  → Blue · Red select"

    def begin_join(self, now: float) -> None:
        self.phase = Phase.JOIN
        self.joined = [False] * self.max_seats
        self.votes = [None] * self.max_seats
        self.profiles = [PlayerProfile() for _ in range(self.max_seats)]
        self.last_result = None
        self.phase_deadline = now + self.join_timeout_s
        self.message = "Press RED to join!"

    def begin_profile(self, *, seed: int | None = None) -> None:
        """Split-screen setup after join — each participant picks call name + buzz sound."""
        if self.participant_count() == 0:
            self.enter_menu()
            return
        self.phase = Phase.PROFILE
        self.phase_deadline = None
        self.call_name_choices = shuffled_call_names(
            rng=random.Random(seed) if seed is not None else None
        )
        n_names = len(self.call_name_choices)
        n_sounds = len(BUZZ_SOUNDS)
        for i in range(self.max_seats):
            self.profiles[i] = PlayerProfile()
        # Unique defaults among participants (by join order of seat index).
        for slot, i in enumerate(self.participants()):
            self.profiles[i] = PlayerProfile(
                call_name_index=slot % n_names,
                buzz_sound_index=slot % n_sounds,
                ready=False,
            )
        self.message = "Orange/Blue call name · Green/Yellow sound · Red Ready"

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
        self.spin_highlight = None
        self._spin_started_at = None
        self._spin_plan = []
        self._spin_plan_index = 0
        self.reveal_line = ""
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

        if self.phase == Phase.PROFILE:
            self._handle_profile(events, now)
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
            self.pending_sfx.append(self.profiles[e.controller].buzz_pack().id)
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

    def _handle_profile(self, events: Sequence[BuzzEvent], now: float) -> None:
        names = self.call_name_choices or list(CALL_NAMES)
        n_names = len(names)
        n_sounds = len(BUZZ_SOUNDS)
        for e in events:
            seat = e.controller
            if not self.is_joined(seat):
                continue
            profile = self.profiles[seat]

            if e.kind == "buzz":
                profile.ready = not profile.ready
                self.message = f"Ready {self.ready_count()}/{self.participant_count()}"
                if self.all_ready():
                    self.start_match(now)
                continue

            if profile.ready:
                # Locked until they un-ready with red.
                continue
            if e.kind != "answer" or e.answer is None:
                continue

            if e.answer == ORANGE:
                profile.call_name_index = self._step_unique_index(
                    profile.call_name_index,
                    -1,
                    n_names,
                    self.taken_call_name_indices(except_seat=seat),
                )
            elif e.answer == BLUE:
                profile.call_name_index = self._step_unique_index(
                    profile.call_name_index,
                    1,
                    n_names,
                    self.taken_call_name_indices(except_seat=seat),
                )
            elif e.answer in (GREEN, YELLOW):
                delta = -1 if e.answer == GREEN else 1
                profile.buzz_sound_index = self._step_unique_index(
                    profile.buzz_sound_index,
                    delta,
                    n_sounds,
                    self.taken_buzz_indices(except_seat=seat),
                )
                # Audition the (possibly new) pack while browsing.
                self.pending_sfx.append(profile.buzz_pack().id)

    def tick(self, now: float) -> None:
        if self.phase == Phase.SPIN:
            self._tick_spin_flash(now)

        if self.phase_deadline is None:
            return
        if now < self.phase_deadline:
            return

        if self.phase == Phase.JOIN:
            if self.participant_count() == 0:
                self.enter_menu()
                self.message = "Nobody joined"
            else:
                self.begin_profile()
        elif self.phase == Phase.WAIT_VOTE:
            self._begin_spin(now, timed_out=True)
        elif self.phase == Phase.SPIN:
            self._enter_reveal(now)
        elif self.phase == Phase.REVEAL:
            self.index += 1
            self._begin_question(now)

    def _resolve_votes(self, now: float, *, timed_out: bool) -> None:
        """All answers in (or timeout) → casino spin, then reveal."""
        self._begin_spin(now, timed_out=timed_out)

    def _begin_spin(self, now: float, *, timed_out: bool) -> None:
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
        self.phase = Phase.SPIN
        self._spin_started_at = now
        self._spin_rng = random.Random(int(now * 1000) ^ self.index)
        target = q.correct if q is not None else 0
        self._spin_plan = self._build_spin_plan(now, target)
        self._spin_plan_index = 0
        self.spin_highlight = self._spin_plan[0][1] if self._spin_plan else target
        # Hold on the final tile a beat after the last flip.
        last_t = self._spin_plan[-1][0] if self._spin_plan else now
        self.phase_deadline = max(now + self.spin_seconds, last_t + 0.35)
        self._tick_spin_flash(now)
        self.message = "And the answer is…"

    def _build_spin_plan(self, now: float, correct: int) -> list[tuple[float, int]]:
        """Fast scramble → decelerate → settle on `correct`."""
        # More steps = faster early scramble; ease-out intervals stretch the finish.
        n_steps = max(18, int(self.spin_seconds * 12))
        seq: list[int] = []
        cur = self._spin_rng.randrange(4)
        for i in range(n_steps - 1):
            progress = i / max(1, n_steps - 2)
            options = [x for x in range(4) if x != cur]
            # Keep the true answer rare until the final stretch.
            if progress < 0.72:
                options = [x for x in options if x != correct] or options
            elif progress > 0.88 and correct in options and self._spin_rng.random() < 0.55:
                cur = correct
                seq.append(cur)
                continue
            cur = self._spin_rng.choice(options)
            seq.append(cur)
        if not seq or seq[-1] == correct:
            # Approach from a neighbor so the last tick feels like a land.
            seq.append((correct + self._spin_rng.choice((1, 2, 3))) % 4)
        seq.append(correct)

        # Ease-out intervals: whip fast, then crawl onto the answer.
        raw_gaps = []
        for i in range(len(seq)):
            p = i / max(1, len(seq) - 1)
            raw_gaps.append(0.035 + 0.38 * (p**2.4))
        raw_total = sum(raw_gaps)
        scale = self.spin_seconds / max(0.001, raw_total)
        plan: list[tuple[float, int]] = []
        t = now
        for idx, gap in zip(seq, raw_gaps):
            plan.append((t, idx))
            t += gap * scale
        return plan

    def _tick_spin_flash(self, now: float) -> None:
        if self.phase != Phase.SPIN or not self._spin_plan:
            return
        while (
            self._spin_plan_index + 1 < len(self._spin_plan)
            and now >= self._spin_plan[self._spin_plan_index + 1][0]
        ):
            self._spin_plan_index += 1
        self.spin_highlight = self._spin_plan[self._spin_plan_index][1]

    def _enter_reveal(self, now: float) -> None:
        q = self.current
        if q is not None:
            self.spin_highlight = q.correct
        self.phase = Phase.REVEAL
        self._reveal_started_at = now
        self.phase_deadline = now + self.reveal_seconds
        result = self.last_result
        if result is None:
            self.reveal_line = "Reveal"
            self.message = self.reveal_line
            return

        correct_names = [self.display_name(i) for i in result.correct_players]
        wrong_names = [
            self.display_name(i)
            for i in self.participants()
            if i not in result.correct_players and result.votes[i] is not None
        ]
        timed_out_empty = bool(result.timed_out and not result.any_votes)
        self.reveal_line = pick_reveal_line(
            correct_names=correct_names,
            wrong_names=wrong_names,
            timed_out_empty=timed_out_empty,
            rng=self._spin_rng,
        )
        self.message = self.reveal_line

    def hold_reveal_until(self, until: float) -> None:
        """Keep REVEAL up so banter TTS can finish (clamped to reveal_max_seconds)."""
        if self.phase != Phase.REVEAL or self._reveal_started_at is None:
            return
        min_until = self._reveal_started_at + self.reveal_seconds
        max_until = self._reveal_started_at + self.reveal_max_seconds
        target = min(max(until, min_until), max_until)
        if self.phase_deadline is None or target > self.phase_deadline:
            self.phase_deadline = target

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

        if self.phase == Phase.PROFILE:
            leds = []
            for i in range(self.max_seats):
                if not self.joined[i]:
                    leds.append(False)
                elif self.profiles[i].ready:
                    leds.append(True)
                else:
                    leds.append(blink_on)
            return (leds[0], leds[1], leds[2], leds[3])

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

        if self.phase == Phase.SPIN:
            # Chase lights while the board searches.
            return tuple(blink_on for _ in range(self.max_seats))  # type: ignore[return-value]

        if self.phase == Phase.REVEAL and self.last_result is not None:
            correct = set(self.last_result.correct_players)
            return tuple(i in correct for i in range(self.max_seats))  # type: ignore[return-value]

        return (False, False, False, False)
