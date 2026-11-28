"""Unit tests for Buzz HID parsing and game flow (no hardware required)."""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from quiz_buzz.buzz_hid import BuzzEvent, ControllerState, edges_from_states, parse_button_bits
from quiz_buzz.game import MENU_EXIT, MENU_PLAY, GameState, Phase
from quiz_buzz.questions import load_questions
from quiz_buzz.tts import cache_key, question_speech


def _report(*controller_bits: int, with_id: bool = True) -> bytes:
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


def _join_all(g: GameState, now: float, seats: list[int] | None = None) -> None:
    """Join seats, complete profile Ready for each, land on WAIT_VOTE."""
    seats = seats if seats is not None else [0, 1, 2, 3]
    g.begin_join(now)
    for i in seats:
        g.handle_events([BuzzEvent(i, "buzz")], now)
    g.begin_profile(seed=0)
    for i in seats:
        g.handle_events([BuzzEvent(i, "buzz")], now)  # Ready


def _finish_spin(g: GameState, now: float) -> float:
    """Advance past casino spin into REVEAL; returns new now."""
    if g.phase != Phase.SPIN:
        return now
    later = (g.phase_deadline or now) + 0.01
    g.tick(later)
    return later


class ParseTests(unittest.TestCase):
    def test_p1_red(self) -> None:
        states = parse_button_bits(_report(0b00001, 0, 0, 0))
        self.assertTrue(states[0].red)

    def test_p1_colors(self) -> None:
        states = parse_button_bits(_report(0b10000, 0, 0, 0))
        self.assertTrue(states[0].blue)
        states = parse_button_bits(_report(0b01000, 0, 0, 0))
        self.assertTrue(states[0].orange)

    def test_edges(self) -> None:
        prev = [ControllerState() for _ in range(4)]
        curr = parse_button_bits(_report(0b00001, 0, 0, 0))
        ev = edges_from_states(prev, curr)
        self.assertEqual(ev[0].kind, "buzz")


class GameTests(unittest.TestCase):
    def test_menu_nav_and_play(self) -> None:
        qs = load_questions(ROOT / "data" / "questions.json", shuffle=False)[:2]
        g = GameState(questions=qs)
        now = 1.0
        self.assertEqual(g.phase, Phase.MENU)
        self.assertEqual(g.menu_index, MENU_PLAY)
        g.handle_events([BuzzEvent(0, "answer", 1)], now)  # orange → Exit
        self.assertEqual(g.menu_index, MENU_EXIT)
        g.handle_events([BuzzEvent(2, "answer", 0)], now)  # blue → Play
        self.assertEqual(g.menu_index, MENU_PLAY)
        g.handle_events([BuzzEvent(1, "buzz")], now)
        self.assertEqual(g.phase, Phase.JOIN)

    def test_menu_exit(self) -> None:
        qs = load_questions(ROOT / "data" / "questions.json", shuffle=False)[:1]
        g = GameState(questions=qs)
        g.menu_index = MENU_EXIT
        g.handle_events([BuzzEvent(0, "buzz")], 0.0)
        self.assertTrue(g.request_quit)

    def test_join_window(self) -> None:
        qs = load_questions(ROOT / "data" / "questions.json", shuffle=False)[:1]
        g = GameState(questions=qs, join_timeout_s=5.0, reveal_seconds=0.01)
        now = 10.0
        g.begin_join(now)
        g.handle_events([BuzzEvent(0, "buzz"), BuzzEvent(3, "buzz")], now)
        self.assertEqual(g.participant_count(), 2)
        g.tick(now + 5.01)
        self.assertEqual(g.phase, Phase.PROFILE)
        self.assertEqual(g.participants(), [0, 3])

    def test_profile_setup_then_match(self) -> None:
        from quiz_buzz.profiles import BUZZ_SOUNDS, CALL_NAMES

        qs = load_questions(ROOT / "data" / "questions.json", shuffle=False)[:1]
        g = GameState(questions=qs, vote_timeout_s=15, reveal_seconds=0.01)
        now = 20.0
        g.begin_join(now)
        g.handle_events([BuzzEvent(0, "buzz"), BuzzEvent(1, "buzz")], now)
        g.begin_profile(seed=42)
        self.assertEqual(g.phase, Phase.PROFILE)
        self.assertEqual(len(g.call_name_choices), len(CALL_NAMES))
        self.assertEqual(set(g.call_name_choices), set(CALL_NAMES))
        self.assertEqual(len(BUZZ_SOUNDS), 4)
        self.assertNotEqual(g.profiles[0].call_name_index, g.profiles[1].call_name_index)
        self.assertNotEqual(g.profiles[0].buzz_sound_index, g.profiles[1].buzz_sound_index)

        # P1 browse call names with blue — must skip P2's name
        p2_name = g.profiles[1].call_name_index
        before = g.profiles[0].call_name_index
        g.handle_events([BuzzEvent(0, "answer", 0)], now)  # blue → next free
        self.assertNotEqual(g.profiles[0].call_name_index, before)
        self.assertNotEqual(g.profiles[0].call_name_index, p2_name)
        self.assertEqual(g.profiles[0].buzz_sound(), BUZZ_SOUNDS[g.profiles[0].buzz_sound_index].label)

        # Non-participant ignored
        g.handle_events([BuzzEvent(2, "buzz")], now)
        self.assertFalse(g.profiles[2].ready)

        g.handle_events([BuzzEvent(0, "buzz")], now)  # P1 Ready
        self.assertTrue(g.profiles[0].ready)
        self.assertEqual(g.phase, Phase.PROFILE)
        # Locked while ready — blue should not change name
        locked = g.profiles[0].call_name_index
        g.handle_events([BuzzEvent(0, "answer", 0)], now)
        self.assertEqual(g.profiles[0].call_name_index, locked)

        g.handle_events([BuzzEvent(1, "buzz")], now)  # P2 Ready → start match
        self.assertEqual(g.phase, Phase.WAIT_VOTE)
        self.assertEqual(g.display_name(0), g.call_name_choices[g.profiles[0].call_name_index])

    def test_profile_unique_buzz_skip(self) -> None:
        qs = load_questions(ROOT / "data" / "questions.json", shuffle=False)[:1]
        g = GameState(questions=qs)
        now = 1.0
        g.begin_join(now)
        for i in range(4):
            g.handle_events([BuzzEvent(i, "buzz")], now)
        g.begin_profile(seed=1)
        claimed = {g.profiles[i].buzz_sound_index for i in range(4)}
        self.assertEqual(claimed, {0, 1, 2, 3})
        # Yellow browse with all sounds taken → stay put, still preview
        before = g.profiles[0].buzz_sound_index
        g.handle_events([BuzzEvent(0, "answer", 3)], now)
        self.assertEqual(g.profiles[0].buzz_sound_index, before)
        self.assertEqual(g.drain_sfx(), [g.profiles[0].buzz_pack().id])

    def test_profile_buzz_browse_previews(self) -> None:
        qs = load_questions(ROOT / "data" / "questions.json", shuffle=False)[:1]
        g = GameState(questions=qs)
        now = 2.0
        g.begin_join(now)
        g.handle_events([BuzzEvent(0, "buzz"), BuzzEvent(1, "buzz")], now)
        g.begin_profile(seed=7)
        g.drain_sfx()
        g.handle_events([BuzzEvent(0, "answer", 3)], now)  # yellow → next free sound
        self.assertEqual(g.drain_sfx(), [g.profiles[0].buzz_pack().id])
        self.assertNotEqual(g.profiles[0].buzz_sound_index, g.profiles[1].buzz_sound_index)

    def test_vote_queues_buzz_sfx(self) -> None:
        qs = load_questions(ROOT / "data" / "questions.json", shuffle=False)[:1]
        g = GameState(questions=qs, vote_timeout_s=15, reveal_seconds=0.01)
        now = 3.0
        _join_all(g, now, seats=[0, 1])
        sound_id = g.profiles[0].buzz_pack().id
        g.handle_events([BuzzEvent(0, "answer", 0)], now)
        self.assertEqual(g.drain_sfx(), [sound_id])
        self.assertEqual(g.drain_sfx(), [])

    def test_join_nobody_returns_menu(self) -> None:
        qs = load_questions(ROOT / "data" / "questions.json", shuffle=False)[:1]
        g = GameState(questions=qs, join_timeout_s=1.0)
        now = 1.0
        g.begin_join(now)
        g.tick(now + 1.01)
        self.assertEqual(g.phase, Phase.MENU)

    def test_all_vote_early_reveal(self) -> None:
        qs = load_questions(ROOT / "data" / "questions.json", shuffle=False)[:3]
        g = GameState(questions=qs, vote_timeout_s=15, spin_seconds=0.01, reveal_seconds=0.01)
        now = time.monotonic()
        _join_all(g, now)
        self.assertEqual(g.phase, Phase.WAIT_VOTE)
        correct = g.current.correct  # type: ignore[union-attr]
        wrong = (correct + 1) % 4
        g.handle_events([BuzzEvent(0, "answer", correct)], now)
        g.handle_events([BuzzEvent(1, "answer", wrong)], now)
        g.handle_events([BuzzEvent(2, "answer", correct)], now)
        g.handle_events([BuzzEvent(3, "answer", wrong)], now)
        self.assertEqual(g.phase, Phase.SPIN)
        self.assertEqual(sorted(g.last_result.correct_players), [0, 2])  # type: ignore[union-attr]
        self.assertEqual(g.scores, [1, 0, 1, 0])
        now = _finish_spin(g, now)
        self.assertEqual(g.phase, Phase.REVEAL)
        self.assertEqual(g.spin_highlight, correct)

    def test_two_player_all_voted(self) -> None:
        qs = load_questions(ROOT / "data" / "questions.json", shuffle=False)[:1]
        g = GameState(questions=qs, vote_timeout_s=15, spin_seconds=0.01, reveal_seconds=0.01)
        now = 5.0
        _join_all(g, now, seats=[1, 2])
        correct = g.current.correct  # type: ignore[union-attr]
        g.handle_events([BuzzEvent(1, "answer", correct)], now)
        self.assertEqual(g.phase, Phase.WAIT_VOTE)
        g.handle_events([BuzzEvent(2, "answer", correct)], now)
        self.assertEqual(g.phase, Phase.SPIN)
        _finish_spin(g, now)
        self.assertEqual(g.phase, Phase.REVEAL)
        # Non-participants cannot force wait
        self.assertEqual(g.scores[0], 0)
        self.assertEqual(g.scores[1], 1)
        self.assertEqual(g.scores[2], 1)

    def test_timeout_partial_votes(self) -> None:
        qs = load_questions(ROOT / "data" / "questions.json", shuffle=False)[:1]
        g = GameState(questions=qs, vote_timeout_s=1.0, spin_seconds=0.01, reveal_seconds=0.01)
        now = 10.0
        _join_all(g, now)
        correct = g.current.correct  # type: ignore[union-attr]
        g.handle_events([BuzzEvent(1, "answer", correct)], now)
        g.tick(now + 1.01)
        self.assertEqual(g.phase, Phase.SPIN)
        _finish_spin(g, now + 1.01)
        self.assertEqual(g.phase, Phase.REVEAL)
        self.assertEqual(g.scores[1], 1)

    def test_casino_spin_cycles_highlight(self) -> None:
        qs = load_questions(ROOT / "data" / "questions.json", shuffle=False)[:1]
        g = GameState(questions=qs, vote_timeout_s=15, spin_seconds=3.0, reveal_seconds=0.01)
        now = 50.0
        _join_all(g, now, seats=[0])
        g.handle_events([BuzzEvent(0, "answer", 0)], now)
        self.assertEqual(g.phase, Phase.SPIN)
        self.assertGreaterEqual(len(g._spin_plan), 10)
        # Early flips are quicker than late ones (fast → slow).
        gaps = [g._spin_plan[i + 1][0] - g._spin_plan[i][0] for i in range(len(g._spin_plan) - 1)]
        self.assertLess(gaps[0], gaps[-1])
        self.assertEqual(g._spin_plan[-1][1], g.current.correct)  # type: ignore[union-attr]
        seen: set[int] = set()
        t = now
        for _ in range(80):
            t += 0.05
            g.tick(t)
            if g.spin_highlight is not None:
                seen.add(g.spin_highlight)
            if g.phase == Phase.REVEAL:
                break
        self.assertGreaterEqual(len(seen), 3)
        self.assertEqual(g.phase, Phase.REVEAL)
        self.assertEqual(g.spin_highlight, g.current.correct)  # type: ignore[union-attr]
        self.assertTrue(g.reveal_line)

    def test_reveal_banter_uses_names(self) -> None:
        from quiz_buzz.banter import pick_reveal_line

        line = pick_reveal_line(
            correct_names=["Thunderclap"],
            wrong_names=["Sir Buzzalot"],
            timed_out_empty=False,
            rng=__import__("random").Random(1),
        )
        self.assertTrue("Thunderclap" in line or "Sir Buzzalot" in line)

    def test_reveal_holds_for_tts(self) -> None:
        qs = load_questions(ROOT / "data" / "questions.json", shuffle=False)[:1]
        g = GameState(
            questions=qs,
            vote_timeout_s=15,
            spin_seconds=0.01,
            reveal_seconds=1.0,
            reveal_max_seconds=10.0,
        )
        now = 80.0
        _join_all(g, now, seats=[0])
        g.handle_events([BuzzEvent(0, "answer", 0)], now)
        now = _finish_spin(g, now)
        self.assertEqual(g.phase, Phase.REVEAL)
        started = g._reveal_started_at
        assert started is not None
        g.hold_reveal_until(started + 6.0)
        self.assertAlmostEqual(g.phase_deadline or 0.0, started + 6.0, places=3)
        g.tick(started + 1.5)
        self.assertEqual(g.phase, Phase.REVEAL)
        g.tick((g.phase_deadline or started) + 0.01)
        self.assertEqual(g.phase, Phase.FINAL)  # only one question

    def test_led_blink_until_voted(self) -> None:
        qs = load_questions(ROOT / "data" / "questions.json", shuffle=False)[:2]
        g = GameState(questions=qs, vote_timeout_s=15, reveal_seconds=1.0)
        now = 100.0
        _join_all(g, now, seats=[0, 2])
        # non-participants stay off; participants blink
        self.assertEqual(g.led_states(now, blink_hz=2.0), (True, False, True, False))
        self.assertEqual(g.led_states(now + 0.26, blink_hz=2.0), (False, False, False, False))
        g.handle_events([BuzzEvent(2, "answer", 0)], now)
        self.assertEqual(g.led_states(now + 0.26, blink_hz=2.0), (False, False, True, False))

    def test_question_pack_size(self) -> None:
        qs = load_questions(ROOT / "data" / "questions.json", shuffle=False)
        self.assertGreaterEqual(len(qs), 40)


class TtsHelperTests(unittest.TestCase):
    def test_question_speech(self) -> None:
        self.assertEqual(question_speech(3, "  What is  water? "), "Question 3. What is water?")

    def test_cache_key_stable(self) -> None:
        a = cache_key("Hello", "voice", "model")
        b = cache_key("Hello", "voice", "model")
        self.assertEqual(a, b)


if __name__ == "__main__":
    unittest.main()
