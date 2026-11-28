"""Background music for QuizBuzz (pygame.mixer.music)."""

from __future__ import annotations

import sys
from pathlib import Path


def default_music_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "data" / "music"


RUNNING_OUT_OF_TIME = "running-out-of-time.mp3"


class MusicPlayer:
    """Question-timer BGM on the dedicated mixer.music channel."""

    def __init__(self, music_dir: Path | None = None) -> None:
        self.music_dir = music_dir or default_music_dir()
        self._current: str | None = None
        self._ready = False

    def ensure(self) -> bool:
        if self._ready:
            return True
        try:
            import pygame

            if not pygame.mixer.get_init():
                pygame.mixer.init(frequency=44100, size=-16, channels=2, buffer=512)
            self._ready = True
        except Exception as exc:  # noqa: BLE001
            print(f"[music] init failed: {exc}", file=sys.stderr)
            self._ready = False
        return self._ready

    def play_loop(self, filename: str = RUNNING_OUT_OF_TIME, *, volume: float = 0.16) -> None:
        if not self.ensure():
            return
        path = self.music_dir / filename
        if not path.is_file():
            print(f"[music] missing {path}", file=sys.stderr)
            return
        try:
            import pygame

            if self._current == filename and pygame.mixer.music.get_busy():
                return
            pygame.mixer.music.load(str(path))
            pygame.mixer.music.set_volume(max(0.0, min(1.0, volume)))
            pygame.mixer.music.play(loops=-1)
            self._current = filename
        except Exception as exc:  # noqa: BLE001
            print(f"[music] play failed: {exc}", file=sys.stderr)

    def stop(self) -> None:
        if not self._ready:
            return
        try:
            import pygame

            if pygame.mixer.get_init():
                pygame.mixer.music.stop()
        except Exception:  # noqa: BLE001
            pass
        self._current = None
