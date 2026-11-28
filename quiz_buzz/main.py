"""QuizBuzz host UI (pygame) + game loop."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import pygame

from .buzz_hid import ANSWER_TO_COLOR, BuzzDevice, BuzzEvent, describe_connection
from .game import MENU_LABELS, GameState, Phase
from .questions import COLOR_ORDER, load_questions
from .tts import (
    DEFAULT_INSTRUCT,
    DEFAULT_MODEL,
    DEFAULT_TEMPERATURE,
    DEFAULT_TOP_K,
    DEFAULT_TOP_P,
    VoiceAnnouncer,
    question_speech,
)

# Buzz button colors (screen + controller)
COLORS = {
    "bg": (12, 12, 16),
    "panel": (24, 24, 32),
    "text": (245, 245, 245),
    "muted": (160, 160, 175),
    "accent": (255, 70, 70),
    "blue": (40, 110, 230),
    "orange": (235, 130, 30),
    "green": (40, 170, 80),
    "yellow": (230, 200, 40),
    "correct": (60, 200, 110),
    "wrong": (210, 60, 60),
    "dim": (40, 40, 50),
}

PLAYER_NAMES = ("P1", "P2", "P3", "P4")


def _wrap(font: pygame.font.Font, text: str, max_width: int) -> list[str]:
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        trial = f"{current} {word}"
        if font.size(trial)[0] <= max_width:
            current = trial
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def _blit_centered(surface: pygame.Surface, font: pygame.font.Font, text: str, center: tuple[int, int], color: tuple[int, int, int]) -> None:
    img = font.render(text, True, color)
    surface.blit(img, img.get_rect(center=center))


class HostApp:
    def __init__(
        self,
        *,
        questions_path: Path | None,
        fullscreen: bool,
        limit: int | None,
        window_size: tuple[int, int] = (1280, 800),
        voice: VoiceAnnouncer | None = None,
    ) -> None:
        pygame.init()
        pygame.display.set_caption("QuizBuzz")
        flags = pygame.FULLSCREEN if fullscreen else 0
        self.screen = pygame.display.set_mode(window_size, flags)
        self.clock = pygame.time.Clock()
        self.font_xl = pygame.font.SysFont("Avenir Next", 64, bold=True)
        self.font_lg = pygame.font.SysFont("Avenir Next", 42, bold=True)
        self.font_md = pygame.font.SysFont("Avenir Next", 28)
        self.font_sm = pygame.font.SysFont("Avenir Next", 22)
        self.font_tiny = pygame.font.SysFont("Avenir Next", 18)

        questions = load_questions(questions_path, shuffle=True)
        if limit is not None:
            questions = questions[: max(1, limit)]
        self.game = GameState(questions=questions)
        self.buzz = BuzzDevice()
        self.buzz.open()
        self.voice = voice or VoiceAnnouncer(enabled=False)
        self._led_refresh_at = 0.0
        self._last_phase: Phase | None = None
        self._last_index: int | None = None
        self._last_result_id: int | None = None
        self._kb_player = 0  # keyboard vote target (0–3)
        self._buzz_retry_at = 0.0
        self.running = True
        self.fullscreen = fullscreen

    def close(self) -> None:
        self.voice.close()
        self.buzz.close()
        pygame.quit()

    def run(self) -> None:
        if self.game.phase == Phase.MENU and self.voice.status.ready:
            self.voice.speak_cue("welcome", interrupt=False)
            self._prefetch_question(0)
        while self.running:
            now = time.monotonic()
            prev_phase = self.game.phase
            prev_index = self.game.index
            self._handle_pygame_events(now)
            events = self._poll_input()
            self.game.handle_events(events, now)
            self.game.tick(now)
            if self.game.request_quit:
                self.running = False
                break
            self._on_game_changed(prev_phase, prev_index)
            self.voice.tick()
            self._sync_leds(now)
            self._draw(now)
            pygame.display.flip()
            self.clock.tick(60)
        self.close()

    def _prefetch_question(self, index: int) -> None:
        if 0 <= index < len(self.game.questions):
            q = self.game.questions[index]
            self.voice.prefetch(question_speech(index + 1, q.question))

    def _on_game_changed(self, prev_phase: Phase, prev_index: int) -> None:
        g = self.game
        if g.phase == Phase.JOIN and prev_phase != Phase.JOIN:
            self.voice.stop_playback()

        if g.phase == Phase.WAIT_VOTE and (prev_phase != Phase.WAIT_VOTE or prev_index != g.index):
            q = g.current
            if q is not None:
                self.voice.speak(question_speech(g.question_number, q.question))
                self._prefetch_question(g.index + 1)

        if g.phase == Phase.REVEAL and g.last_result is not None:
            rid = id(g.last_result)
            if rid != self._last_result_id:
                self._last_result_id = rid
                self.voice.stop_playback()
                if g.last_result.any_correct:
                    self.voice.speak_cue("correct")
                elif not g.last_result.any_votes:
                    self.voice.speak_cue("times_up")
                else:
                    self.voice.speak_cue("wrong")

        if g.phase == Phase.FINAL and prev_phase != Phase.FINAL:
            self.voice.speak_cue("final")

        self._last_phase = g.phase
        self._last_index = g.index

    def _poll_input(self) -> list[BuzzEvent]:
        now = time.monotonic()
        if not self.buzz.connected:
            if now >= self._buzz_retry_at:
                self.buzz.open()
                self._buzz_retry_at = now + (0.5 if self.buzz.connected else 1.5)
            return []
        return self.buzz.poll()

    def _sync_leds(self, now: float) -> None:
        if not self.buzz.connected:
            return
        self.buzz.set_leds(*self.game.led_states(now))
        if now >= self._led_refresh_at:
            self.buzz.refresh_leds()
            self._led_refresh_at = now + 15.0

    def _handle_pygame_events(self, now: float) -> None:
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                self.running = False
            elif event.type == pygame.KEYDOWN:
                if event.key in (pygame.K_ESCAPE, pygame.K_q):
                    self.running = False
                elif event.key == pygame.K_f:
                    self._toggle_fullscreen()
                else:
                    self._keyboard_as_buzz(event.key, now)

    def _toggle_fullscreen(self) -> None:
        self.fullscreen = not self.fullscreen
        size = (1280, 800)
        flags = pygame.FULLSCREEN if self.fullscreen else 0
        self.screen = pygame.display.set_mode(size if not self.fullscreen else (0, 0), flags)

    def _keyboard_as_buzz(self, key: int, now: float) -> None:
        """Keyboard mirrors Buzz: orange/left, blue/right, red/select; 1–4 + colors to vote."""
        synthetic: list[BuzzEvent] = []
        phase = self.game.phase
        if key in (pygame.K_SPACE, pygame.K_RETURN):
            synthetic.append(BuzzEvent(0, "buzz"))
        elif key == pygame.K_LEFT or key == pygame.K_o:
            if phase == Phase.MENU:
                synthetic.append(BuzzEvent(0, "answer", 1))  # orange = left
            elif phase == Phase.WAIT_VOTE:
                synthetic.append(BuzzEvent(self._kb_player, "answer", 1))
        elif key == pygame.K_RIGHT or key == pygame.K_b:
            if phase == Phase.MENU:
                synthetic.append(BuzzEvent(0, "answer", 0))  # blue = right
            elif phase == Phase.WAIT_VOTE:
                synthetic.append(BuzzEvent(self._kb_player, "answer", 0))
        elif key == pygame.K_1:
            self._kb_player = 0
            if phase == Phase.JOIN:
                synthetic.append(BuzzEvent(0, "buzz"))
        elif key == pygame.K_2:
            self._kb_player = 1
            if phase == Phase.JOIN:
                synthetic.append(BuzzEvent(1, "buzz"))
        elif key == pygame.K_3:
            self._kb_player = 2
            if phase == Phase.JOIN:
                synthetic.append(BuzzEvent(2, "buzz"))
        elif key == pygame.K_4:
            self._kb_player = 3
            if phase == Phase.JOIN:
                synthetic.append(BuzzEvent(3, "buzz"))
        else:
            mapping = {
                pygame.K_g: 2,
                pygame.K_y: 3,
                pygame.K_DOWN: 1,
                pygame.K_UP: 3,
            }
            if key in mapping and phase == Phase.WAIT_VOTE:
                synthetic.append(BuzzEvent(self._kb_player, "answer", mapping[key]))
        if synthetic:
            self.game.handle_events(synthetic, now)

    def _draw(self, now: float) -> None:
        screen = self.screen
        w, h = screen.get_size()
        screen.fill(COLORS["bg"])
        self._draw_header(w)
        phase = self.game.phase
        if phase == Phase.MENU:
            self._draw_menu(w, h)
        elif phase == Phase.JOIN:
            self._draw_join(w, h, now)
        elif phase == Phase.FINAL:
            self._draw_final(w, h)
        else:
            self._draw_round(w, h, now)
        self._draw_footer(w, h)

    def _draw_header(self, w: int) -> None:
        title = self.font_lg.render("QuizBuzz", True, COLORS["accent"])
        self.screen.blit(title, (40, 24))
        status = describe_connection() if self.buzz.connected else (self.buzz.last_error or "Buzz: not connected")
        color = COLORS["correct"] if self.buzz.connected else COLORS["wrong"]
        self.screen.blit(self.font_sm.render(status, True, color), (40, 78))
        if self.voice.enabled:
            vcolor = COLORS["correct"] if self.voice.status.ready else COLORS["wrong"]
            self.screen.blit(self.font_tiny.render(self.voice.status.detail, True, vcolor), (40, 100))
        x = w - 40
        for i in range(3, -1, -1):
            active = self.game.is_joined(i) or self.game.phase in (Phase.MENU, Phase.JOIN)
            label = f"{PLAYER_NAMES[i]} {self.game.scores[i]}"
            img = self.font_sm.render(label, True, COLORS["text"] if active else COLORS["dim"])
            x -= img.get_width()
            self.screen.blit(img, (x, 36))
            dot = COLORS["dim"]
            if self.game.phase == Phase.JOIN and self.game.is_joined(i):
                dot = COLORS["correct"]
            elif self.game.phase == Phase.WAIT_VOTE and self.game.has_voted(i):
                dot = COLORS["correct"]
            elif self.game.phase == Phase.REVEAL and self.game.last_result and i in self.game.last_result.correct_players:
                dot = COLORS["accent"]
            pygame.draw.circle(self.screen, dot, (x - 14, 48), 8)
            x -= 36

    def _draw_menu(self, w: int, h: int) -> None:
        _blit_centered(self.screen, self.font_xl, "QuizBuzz", (w // 2, h // 2 - 140), COLORS["text"])
        _blit_centered(
            self.screen,
            self.font_md,
            f"{self.game.total} questions · Orange ←  → Blue · Red select",
            (w // 2, h // 2 - 70),
            COLORS["muted"],
        )
        btn_w, btn_h, gap = 220, 80, 40
        total = 2 * btn_w + gap
        x0 = (w - total) // 2
        y = h // 2 - 10
        for i, label in enumerate(MENU_LABELS):
            rect = pygame.Rect(x0 + i * (btn_w + gap), y, btn_w, btn_h)
            selected = self.game.menu_index == i
            fill = COLORS["accent"] if selected else COLORS["panel"]
            pygame.draw.rect(self.screen, fill, rect, border_radius=16)
            pygame.draw.rect(self.screen, (255, 255, 255), rect, width=3 if selected else 1, border_radius=16)
            _blit_centered(self.screen, self.font_lg, label, rect.center, COLORS["text"])
        self._draw_controller_strip(w, h - 140)

    def _draw_join(self, w: int, h: int, now: float) -> None:
        left = self.game.time_left(now)
        _blit_centered(self.screen, self.font_xl, "Who's playing?", (w // 2, h // 2 - 120), COLORS["text"])
        timer = f"{left:0.1f}s" if left is not None else ""
        _blit_centered(
            self.screen,
            self.font_lg,
            f"Press RED to join  ·  {timer}",
            (w // 2, h // 2 - 40),
            COLORS["accent"],
        )
        _blit_centered(
            self.screen,
            self.font_md,
            f"{self.game.participant_count()} joined",
            (w // 2, h // 2 + 20),
            COLORS["muted"],
        )
        # seats
        chip_w, gap = 140, 20
        total = 4 * chip_w + 3 * gap
        x0 = (w - total) // 2
        y = h // 2 + 80
        for i in range(4):
            rect = pygame.Rect(x0 + i * (chip_w + gap), y, chip_w, 50)
            joined = self.game.is_joined(i)
            fill = COLORS["correct"] if joined else COLORS["panel"]
            pygame.draw.rect(self.screen, fill, rect, border_radius=12)
            label = f"{PLAYER_NAMES[i]} ✓" if joined else f"{PLAYER_NAMES[i]} …"
            _blit_centered(self.screen, self.font_md, label, rect.center, COLORS["text"])

    def _draw_final(self, w: int, h: int) -> None:
        _blit_centered(self.screen, self.font_xl, "Final scores", (w // 2, 160), COLORS["text"])
        ranked = [i for i in sorted(range(4), key=lambda i: self.game.scores[i], reverse=True) if self.game.is_joined(i)]
        if not ranked:
            ranked = list(range(4))
        y = 260
        for place, i in enumerate(ranked, start=1):
            text = f"{place}. {PLAYER_NAMES[i]}  —  {self.game.scores[i]}"
            color = COLORS["accent"] if place == 1 else COLORS["text"]
            _blit_centered(self.screen, self.font_lg, text, (w // 2, y), color)
            y += 70
        _blit_centered(
            self.screen,
            self.font_md,
            "Press RED / Space → main menu",
            (w // 2, h - 120),
            COLORS["muted"],
        )

    def _draw_round(self, w: int, h: int, now: float) -> None:
        g = self.game
        q = g.current
        if q is None:
            return
        meta = f"Question {g.question_number} / {g.total}"
        self.screen.blit(self.font_sm.render(meta, True, COLORS["muted"]), (40, 120))

        # Question text
        max_q_width = w - 120
        lines = _wrap(self.font_lg, q.question, max_q_width)
        y = 160
        for line in lines[:4]:
            self.screen.blit(self.font_lg.render(line, True, COLORS["text"]), (60, y))
            y += 52

        # Status / timer
        left = g.time_left(now)
        status = g.message
        if left is not None and g.phase == Phase.WAIT_VOTE:
            status = f"{g.message}  ·  {left:0.1f}s  ·  {g.votes_cast()}/{g.participant_count()} in"
        _blit_centered(self.screen, self.font_md, status, (w // 2, y + 20), COLORS["accent"])

        # Vote chips for participants only (never which color)
        if g.phase in (Phase.WAIT_VOTE, Phase.REVEAL):
            parts = g.participants() or list(range(4))
            chip_y = y + 56
            gap = 16
            chip_w = 120
            total_w = len(parts) * chip_w + max(0, len(parts) - 1) * gap
            chip_x = (w - total_w) // 2
            for slot, i in enumerate(parts):
                rect = pygame.Rect(chip_x + slot * (chip_w + gap), chip_y, chip_w, 36)
                voted = g.has_voted(i) if g.phase == Phase.WAIT_VOTE else (
                    g.last_result is not None and g.last_result.votes[i] is not None
                )
                correct = g.phase == Phase.REVEAL and g.last_result and i in g.last_result.correct_players
                fill = COLORS["correct"] if correct else (COLORS["panel"] if voted else COLORS["dim"])
                pygame.draw.rect(self.screen, fill, rect, border_radius=10)
                if g.phase == Phase.WAIT_VOTE:
                    label = f"{PLAYER_NAMES[i]} ✓" if voted else f"{PLAYER_NAMES[i]} …"
                elif correct:
                    label = f"{PLAYER_NAMES[i]} ✓"
                elif voted:
                    label = f"{PLAYER_NAMES[i]} ✗"
                else:
                    label = PLAYER_NAMES[i]
                _blit_centered(self.screen, self.font_sm, label, rect.center, COLORS["text"])

        # Answer tiles
        tile_h = 88
        gap = 14
        top = h - 40 - (tile_h * 4 + gap * 3) - 40
        top = max(top, y + 110)
        for idx, (choice, color_name) in enumerate(zip(q.choices, COLOR_ORDER)):
            rect = pygame.Rect(60, top + idx * (tile_h + gap), w - 120, tile_h)
            self._draw_answer_tile(rect, idx, color_name, choice)

    def _draw_answer_tile(self, rect: pygame.Rect, index: int, color_name: str, text: str) -> None:
        g = self.game
        q = g.current
        fill = COLORS[color_name]
        border = (255, 255, 255)
        reveal = g.phase == Phase.REVEAL and g.last_result is not None and q is not None

        if reveal:
            if index == q.correct:
                fill = COLORS["correct"]
            else:
                fill = COLORS["dim"]

        pygame.draw.rect(self.screen, fill, rect, border_radius=16)
        pygame.draw.rect(self.screen, border, rect, width=3, border_radius=16)
        label = f"{color_name.upper()}  ·  {text}"
        img = self.font_md.render(label, True, COLORS["text"])
        self.screen.blit(img, img.get_rect(midleft=(rect.left + 28, rect.centery)))

        if reveal and index == q.correct:
            mark = self.font_sm.render("CORRECT", True, COLORS["text"])
            self.screen.blit(mark, mark.get_rect(midright=(rect.right - 24, rect.centery)))

    def _draw_controller_strip(self, w: int, y: int) -> None:
        states = self.buzz.snapshot() if self.buzz.connected else None
        box_w = min(220, (w - 100) // 4)
        start_x = (w - (box_w * 4 + 30 * 3)) // 2
        for i in range(4):
            rect = pygame.Rect(start_x + i * (box_w + 30), y, box_w, 90)
            pygame.draw.rect(self.screen, COLORS["panel"], rect, border_radius=12)
            _blit_centered(self.screen, self.font_md, PLAYER_NAMES[i], (rect.centerx, rect.top + 28), COLORS["text"])
            cx = rect.centerx
            cy = rect.bottom - 28
            pygame.draw.circle(self.screen, COLORS["accent"], (cx - 48, cy), 10)
            for j, name in enumerate(("blue", "orange", "green", "yellow")):
                pygame.draw.circle(self.screen, COLORS[name], (cx - 16 + j * 22, cy), 8)
            if states and states[i].any_pressed():
                pygame.draw.rect(self.screen, COLORS["correct"], rect, width=3, border_radius=12)

    def _draw_footer(self, w: int, h: int) -> None:
        tip = "Esc quit · F fullscreen · Menu: ←/O →/B · Red/Space select · Join: 1–4"
        img = self.font_tiny.render(tip, True, COLORS["muted"])
        self.screen.blit(img, (40, h - 28))
        mapping = "Orange← Blue→ · Red select/join · colors vote"
        img2 = self.font_tiny.render(mapping, True, COLORS["muted"])
        self.screen.blit(img2, (w - img2.get_width() - 40, h - 28))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="QuizBuzz — local Buzz controller quiz")
    p.add_argument("--questions", type=Path, default=None, help="Path to questions JSON")
    p.add_argument("--fullscreen", action="store_true", help="Start in fullscreen")
    p.add_argument("--limit", type=int, default=None, help="Only play the first N questions (after shuffle)")
    p.add_argument("--window", default="1280x800", help="Window size WxH")
    p.add_argument("--tts", action="store_true", help="Enable local Qwen3-TTS voice (mlx-audio worker)")
    p.add_argument("--tts-python", type=str, default=None, help="Python binary with mlx-audio (else auto-detect)")
    p.add_argument("--tts-model", type=str, default=DEFAULT_MODEL, help="Hugging Face / local MLX model id")
    p.add_argument("--tts-voice", type=str, default=DEFAULT_INSTRUCT, help="VoiceDesign instruct / voice preset")
    p.add_argument(
        "--tts-temperature",
        type=float,
        default=DEFAULT_TEMPERATURE,
        help=f"VoiceDesign sampling temperature (default {DEFAULT_TEMPERATURE}; lower = steadier voice)",
    )
    p.add_argument("--tts-top-k", type=int, default=DEFAULT_TOP_K, help="VoiceDesign top_k")
    p.add_argument("--tts-top-p", type=float, default=DEFAULT_TOP_P, help="VoiceDesign top_p")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        ww, hh = (int(x) for x in args.window.lower().split("x", 1))
    except ValueError:
        print("Invalid --window, expected WxH like 1280x800", file=sys.stderr)
        return 2

    # Smoke-check questions early for clearer errors
    load_questions(args.questions, shuffle=False)

    voice = VoiceAnnouncer(
        enabled=bool(args.tts),
        model=args.tts_model,
        instruct=args.tts_voice,
        temperature=float(args.tts_temperature),
        top_k=int(args.tts_top_k),
        top_p=float(args.tts_top_p),
        python_bin=args.tts_python,
    )
    vstatus = voice.start()
    print(f"Voice: {vstatus.detail}")

    app = HostApp(
        questions_path=args.questions,
        fullscreen=args.fullscreen,
        limit=args.limit,
        window_size=(ww, hh),
        voice=voice,
    )
    print(describe_connection())
    print("Menu: orange← blue→ red=select · Join: red within 5s · Vote: colors (15s)")
    try:
        app.run()
    except KeyboardInterrupt:
        app.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
