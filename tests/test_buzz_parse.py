"""Unit tests for Buzz HID parsing and game flow (no hardware required)."""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from quiz_buzz.buzz_hid import BuzzEvent, ControllerState, edges_from_states, parse_button_bits
from quiz_buzz.game import GameState, Phase
from quiz_buzz.questions import load_questions
from quiz_buzz.tts import cache_key, question_speech, resolve_tts_python


def _report(*controller_bits: int, with_id: bool = True) -> bytes:
    """Build a synthetic 5-byte payload (+ optional report id).

    controller_bits: 4 ints, each 0–31 for that handset's 5 buttons.
    """
    assert len(controller_bits) == 4
    bitfield = 0
    for i, bits in enumerate(controller_bits):
        bitfield |= (bits & 0x1F) << (i * 5)
    payload = bytes(
        [
            0x7F,
            0x7F,
            bitfield & 0xFF,
            (bitfield >> 8) & 0xFF,
            (bitfield >> 16) & 0xFF,
        ]
    )
    return (b"\x00" + payload) if with_id else payload


class ParseTests(unittest.TestCase):
    def test_p1_red(self) -> None:
        states = parse_button_bits(_report(0b00001, 0, 0, 0))
        self.assertTrue(states[0].red)
        self.assertFalse(states[0].blue)

    def test_p1_colors(self) -> None:
        # bits: red=1, yellow=2, green=4, orange=8, blue=16
        states = parse_button_bits(_report(0b10000, 0, 0, 0))  # blue
        self.assertTrue(states[0].blue)
        states = parse_button_bits(_report(0b01000, 0, 0, 0))  # orange
        self.assertTrue(states[0].orange)
        states = parse_button_bits(_report(0b00100, 0, 0, 0))  # green
        self.assertTrue(states[0].green)
        states = parse_button_bits(_report(0b00010, 0, 0, 0))  # yellow
        self.assertTrue(states[0].yellow)

    def test_p3_orange(self) -> None:
        states = parse_button_bits(_report(0, 0, 0b01000, 0))
        self.assertTrue(states[2].orange)

    def test_edges(self) -> None:
        prev = [ControllerState() for _ in range(4)]
        curr = parse_button_bits(_report(0b00001, 0, 0, 0))
        ev = edges_from_states(prev, curr)
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0].kind, "buzz")
        self.assertEqual(ev[0].controller, 0)


class GameTests(unittest.TestCase):
    def test_all_vote_early_reveal(self) -> None:
        qs = load_questions(ROOT / "data" / "questions.json", shuffle=False)[:3]
        g = GameState(questions=qs, vote_timeout_s=15, reveal_seconds=0.01, num_players=4)
        now = time.monotonic()
        g.start(now)
        self.assertEqual(g.phase, Phase.WAIT_VOTE)
        correct = g.current.correct  # type: ignore[union-attr]
        wrong = (correct + 1) % 4
        g.handle_events([BuzzEvent(0, "answer", correct)], now)
        self.assertEqual(g.phase, Phase.WAIT_VOTE)
        self.assertTrue(g.has_voted(0))
        g.handle_events([BuzzEvent(1, "answer", wrong)], now)
        g.handle_events([BuzzEvent(2, "answer", correct)], now)
        g.handle_events([BuzzEvent(3, "answer", wrong)], now)
        self.assertEqual(g.phase, Phase.REVEAL)
        self.assertEqual(sorted(g.last_result.correct_players), [0, 2])  # type: ignore[union-attr]
        self.assertEqual(g.scores, [1, 0, 1, 0])

    def test_timeout_partial_votes(self) -> None:
        qs = load_questions(ROOT / "data" / "questions.json", shuffle=False)[:1]
        g = GameState(questions=qs, vote_timeout_s=1.0, reveal_seconds=0.01)
        now = 10.0
        g.start(now)
        correct = g.current.correct  # type: ignore[union-attr]
        g.handle_events([BuzzEvent(1, "answer", correct)], now)
        g.tick(now + 1.01)
        self.assertEqual(g.phase, Phase.REVEAL)
        self.assertTrue(g.last_result and g.last_result.timed_out)
        self.assertEqual(g.scores[1], 1)
        self.assertEqual(g.scores[0], 0)

    def test_first_vote_locks(self) -> None:
        qs = load_questions(ROOT / "data" / "questions.json", shuffle=False)[:1]
        g = GameState(questions=qs, vote_timeout_s=15, reveal_seconds=1.0)
        now = 1.0
        g.start(now)
        correct = g.current.correct  # type: ignore[union-attr]
        wrong = (correct + 1) % 4
        g.handle_events([BuzzEvent(0, "answer", wrong)], now)
        g.handle_events([BuzzEvent(0, "answer", correct)], now)
        self.assertEqual(g.votes[0], wrong)

    def test_question_pack_size(self) -> None:
        qs = load_questions(ROOT / "data" / "questions.json", shuffle=False)
        self.assertGreaterEqual(len(qs), 40)

    def test_led_blink_until_voted(self) -> None:
        qs = load_questions(ROOT / "data" / "questions.json", shuffle=False)[:2]
        g = GameState(questions=qs, vote_timeout_s=15, reveal_seconds=1.0)
        now = 100.0
        g.start(now)
        self.assertEqual(g.phase, Phase.WAIT_VOTE)
        self.assertEqual(g.led_states(now, blink_hz=2.0), (True, True, True, True))
        self.assertEqual(g.led_states(now + 0.26, blink_hz=2.0), (False, False, False, False))
        g.handle_events([BuzzEvent(2, "answer", 0)], now)
        # P3 solid even during blink-off half-cycle
        self.assertEqual(g.led_states(now + 0.26, blink_hz=2.0), (False, False, True, False))
        # Force reveal via timeout
        g.tick(now + 20)
        self.assertEqual(g.phase, Phase.REVEAL)
        correct = 2 in (g.last_result.correct_players if g.last_result else [])
        leds = g.led_states(now + 20)
        self.assertEqual(leds[2], correct)


class TtsHelperTests(unittest.TestCase):
    def test_question_speech(self) -> None:
        self.assertEqual(question_speech(3, "  What is  water? "), "Question 3. What is water?")

    def test_cache_key_stable(self) -> None:
        a = cache_key("Hello", "voice", "model")
        b = cache_key("Hello", "voice", "model")
        c = cache_key("Hello!", "voice", "model")
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)


if __name__ == "__main__":
    unittest.main()
