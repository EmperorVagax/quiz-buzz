"""
Non-blocking local TTS for QuizBuzz (Qwen3 VoiceDesign via mlx-audio).

Generation runs in a Python 3.12+ worker process (mlx does not track the
quiz-buzz 3.14 venv). Playback uses pygame.mixer on the host UI thread's
schedule without blocking Buzz polling.
"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

DEFAULT_MODEL = "mlx-community/Qwen3-TTS-12Hz-1.7B-VoiceDesign-bf16"
DEFAULT_INSTRUCT = (
    "A clear, warm quiz-show host voice, medium pitch, confident and friendly, "
    "speaking British English."
)

# Short host cues — generated once and reused.
CUE_TEXTS = {
    "buzz_in": "Buzz in!",
    "final": "Final scores!",
    "welcome": "Welcome to Quiz Buzz. Press red on any controller to start.",
}


def default_cache_dir() -> Path:
    env = os.environ.get("QUIZBUZZ_TTS_CACHE")
    if env:
        return Path(env).expanduser()
    return Path(__file__).resolve().parent.parent / ".tts_cache"


def cache_key(text: str, instruct: str, model: str) -> str:
    h = hashlib.sha256()
    h.update(model.encode())
    h.update(b"\0")
    h.update(instruct.encode())
    h.update(b"\0")
    h.update(text.encode())
    return h.hexdigest()[:24]


def question_speech(question_number: int, question: str) -> str:
    """What the host says for a question (choices are shown on screen, not spoken)."""
    q = " ".join(question.strip().split())
    return f"Question {question_number}. {q}"


def resolve_tts_python() -> str | None:
    """Find a Python that can import mlx_audio (prefer QUIZBUZZ_TTS_PYTHON)."""
    candidates: list[str] = []
    env = os.environ.get("QUIZBUZZ_TTS_PYTHON")
    if env:
        candidates.append(env)
    lab = Path("/Users/sjolsthoorn/Development/mlx-audio-lab/.venv/bin/python")
    if lab.exists():
        candidates.append(str(lab))
    for name in ("python3.12", "python3.11", "python3"):
        found = shutil.which(name)
        if found:
            candidates.append(found)

    seen: set[str] = set()
    for cand in candidates:
        if cand in seen:
            continue
        seen.add(cand)
        try:
            r = subprocess.run(
                [cand, "-c", "import mlx_audio.tts.utils"],
                capture_output=True,
                text=True,
                timeout=20,
            )
            if r.returncode == 0:
                return cand
        except (OSError, subprocess.TimeoutExpired):
            continue
    return None


@dataclass
class VoiceStatus:
    enabled: bool
    ready: bool
    detail: str


class VoiceAnnouncer:
    """Async synthesize + pygame playback. Safe no-op when TTS unavailable."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        model: str = DEFAULT_MODEL,
        instruct: str = DEFAULT_INSTRUCT,
        cache_dir: Path | None = None,
        python_bin: str | None = None,
        language: str = "English",
    ) -> None:
        self.enabled = enabled
        self.model = model
        self.instruct = instruct
        self.language = language
        self.cache_dir = cache_dir or default_cache_dir()
        self.python_bin = python_bin
        self.status = VoiceStatus(enabled=enabled, ready=False, detail="disabled")

        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self._req_q: queue.Queue[tuple[str, Path, Callable[[Path | None], None] | None]] = queue.Queue()
        self._worker_thread: threading.Thread | None = None
        self._pending_play: queue.Queue[Path] = queue.Queue()
        self._stop = threading.Event()
        self._inflight: set[str] = set()
        self._mixer_ready = False
        self._speech_pending = False  # speak() requested; wav not playing yet
        self._playback_hold_until: float | None = None

    def start(self) -> VoiceStatus:
        if not self.enabled:
            self.status = VoiceStatus(False, False, "TTS off (pass --tts to enable)")
            return self.status

        py = self.python_bin or resolve_tts_python()
        if not py:
            self.status = VoiceStatus(
                True,
                False,
                "TTS deps missing — install mlx-audio in a Python 3.12 venv "
                "(see README) or set QUIZBUZZ_TTS_PYTHON",
            )
            return self.status

        self.cache_dir.mkdir(parents=True, exist_ok=True)
        worker = Path(__file__).resolve().parent / "tts_worker.py"
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        try:
            self._proc = subprocess.Popen(
                [py, "-u", str(worker), f"--model={self.model}"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                env=env,
            )
        except OSError as exc:
            self.status = VoiceStatus(True, False, f"failed to start TTS worker: {exc}")
            return self.status

        assert self._proc.stdout is not None
        self._drain_stderr()
        # Skip non-JSON noise until the worker's ready/error object appears.
        ready = None
        deadline = time.time() + 180
        last_line = ""
        while time.time() < deadline:
            ready_line = self._proc.stdout.readline()
            if ready_line == "" and self._proc.poll() is not None:
                break
            last_line = ready_line
            try:
                obj = json.loads(ready_line)
            except json.JSONDecodeError:
                continue
            ready = obj
            break
        if ready is None:
            self.status = VoiceStatus(True, False, f"TTS worker bad handshake: {last_line!r}")
            self.close(preserve_status=True)
            return self.status
        if not ready.get("ok"):
            self.status = VoiceStatus(True, False, f"TTS worker: {ready.get('error')}")
            self.close(preserve_status=True)
            return self.status

        self.status = VoiceStatus(True, True, f"TTS ready ({Path(py).name}, {self.model})")
        self._worker_thread = threading.Thread(target=self._request_loop, name="tts-req", daemon=True)
        self._worker_thread.start()
        self._warmup_cues()
        return self.status

    def _drain_stderr(self) -> None:
        if not self._proc or not self._proc.stderr:
            return

        def _reader() -> None:
            assert self._proc and self._proc.stderr
            for line in self._proc.stderr:
                sys.stderr.write(f"[tts] {line}")
                sys.stderr.flush()

        threading.Thread(target=_reader, name="tts-err", daemon=True).start()

    def _warmup_cues(self) -> None:
        for text in CUE_TEXTS.values():
            self.prefetch(text)

    def close(self, *, preserve_status: bool = False) -> None:
        self._stop.set()
        try:
            self.stop_playback()
        except Exception:  # noqa: BLE001
            pass
        proc = self._proc
        self._proc = None
        if proc and proc.stdin:
            try:
                proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                proc.stdin.flush()
            except Exception:  # noqa: BLE001
                pass
            try:
                proc.wait(timeout=3)
            except Exception:  # noqa: BLE001
                proc.kill()
        if not preserve_status:
            self.status = VoiceStatus(self.enabled, False, "stopped")

    def wav_path_for(self, text: str) -> Path:
        key = cache_key(text, self.instruct, self.model)
        return self.cache_dir / f"{key}.wav"

    def prefetch(self, text: str, on_done: Callable[[Path | None], None] | None = None) -> None:
        if not self.status.ready or not text.strip():
            return
        path = self.wav_path_for(text)
        if path.exists() and path.stat().st_size > 0:
            if on_done:
                on_done(path)
            return
        with self._lock:
            if text in self._inflight:
                return
            self._inflight.add(text)
        self._req_q.put((text, path, on_done))

    def speak(self, text: str, *, interrupt: bool = True) -> None:
        """Queue text for synthesis (if needed) then play when ready."""
        if not self.status.ready or not text.strip():
            return

        def _play(path: Path | None) -> None:
            if path is None:
                self._speech_pending = False
                return
            self._pending_play.put(path)

        if interrupt:
            self.stop_playback()
            # Drop older pending plays
            while True:
                try:
                    self._pending_play.get_nowait()
                except queue.Empty:
                    break

        self._speech_pending = True
        self._playback_hold_until = None
        path = self.wav_path_for(text)
        if path.exists() and path.stat().st_size > 0:
            _play(path)
            return
        self.prefetch(text, on_done=_play)

    def speak_cue(self, name: str, *, interrupt: bool = True) -> None:
        text = CUE_TEXTS.get(name)
        if text:
            self.speak(text, interrupt=interrupt)

    def tick(self) -> None:
        """Call from the game loop: start any ready playback (non-blocking)."""
        if not self.status.ready:
            return
        try:
            path = self._pending_play.get_nowait()
        except queue.Empty:
            return
        self._play_file(path)

    def hold_until(self, now: float | None = None) -> float | None:
        """Monotonic time until spoken audio should be allowed to finish (or None)."""
        now = time.monotonic() if now is None else now
        if self._speech_pending or not self._pending_play.empty():
            # Still synthesizing / queued — keep holding briefly; caller rechecks.
            return now + 0.75
        if self._playback_hold_until is not None and now < self._playback_hold_until:
            return self._playback_hold_until
        return None

    def stop_playback(self) -> None:
        self._speech_pending = False
        self._playback_hold_until = None
        if not self._mixer_ready:
            return
        try:
            import pygame

            pygame.mixer.stop()
        except Exception:  # noqa: BLE001
            pass

    def _ensure_mixer(self, sample_rate: int = 24000) -> None:
        if self._mixer_ready:
            return
        import pygame

        if not pygame.mixer.get_init():
            pygame.mixer.init(frequency=sample_rate, size=-16, channels=1, buffer=512)
        self._mixer_ready = True

    def _play_file(self, path: Path) -> None:
        try:
            self._ensure_mixer()
            import pygame

            sound = pygame.mixer.Sound(str(path))
            duration = float(sound.get_length())
            sound.play()
            # Pad so the tail isn't clipped when the next round starts.
            self._playback_hold_until = time.monotonic() + duration + 0.45
            self._speech_pending = False
        except Exception as exc:  # noqa: BLE001
            self._speech_pending = False
            print(f"[tts] playback failed: {exc}", file=sys.stderr)

    def _request_loop(self) -> None:
        while not self._stop.is_set():
            try:
                text, path, on_done = self._req_q.get(timeout=0.2)
            except queue.Empty:
                continue
            ok_path: Path | None = None
            try:
                ok_path = self._synthesize(text, path)
            finally:
                with self._lock:
                    self._inflight.discard(text)
            if on_done:
                try:
                    on_done(ok_path)
                except Exception:  # noqa: BLE001
                    pass

    def _synthesize(self, text: str, path: Path) -> Path | None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.stdout is None:
            return None
        if path.exists() and path.stat().st_size > 0:
            return path
        req = {
            "cmd": "synthesize",
            "text": text,
            "instruct": self.instruct,
            "language": self.language,
            "out": str(path),
        }
        with self._lock:
            try:
                proc.stdin.write(json.dumps(req) + "\n")
                proc.stdin.flush()
                resp = None
                deadline = time.time() + 180
                while time.time() < deadline:
                    line = proc.stdout.readline()
                    if line == "" and proc.poll() is not None:
                        break
                    try:
                        resp = json.loads(line)
                        break
                    except json.JSONDecodeError:
                        continue
            except Exception as exc:  # noqa: BLE001
                print(f"[tts] worker IO error: {exc}", file=sys.stderr)
                return None
        if resp is None:
            print("[tts] no worker response", file=sys.stderr)
            return None
        if not resp.get("ok"):
            print(f"[tts] synth failed: {resp.get('error')}", file=sys.stderr)
            return None
        return Path(resp["path"])
