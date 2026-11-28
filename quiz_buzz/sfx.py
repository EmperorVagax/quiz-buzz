"""Answer-confirm buzz SFX (pygame mixer)."""

from __future__ import annotations

import sys
from pathlib import Path

from .profiles import BUZZ_SOUNDS, BuzzSound, default_buzz_sounds_dir


class BuzzSfxPlayer:
    """Loads the four profile buzz packs and plays them on vote."""

    def __init__(self, sounds_dir: Path | None = None) -> None:
        self.sounds_dir = sounds_dir or default_buzz_sounds_dir()
        self._loaded: dict[str, object] = {}
        self._ready = False

    def ensure(self) -> bool:
        if self._ready:
            return True
        try:
            import pygame

            if not pygame.mixer.get_init():
                pygame.mixer.init(frequency=44100, size=-16, channels=2, buffer=512)
            pygame.mixer.set_num_channels(max(8, pygame.mixer.get_num_channels()))
            for pack in BUZZ_SOUNDS:
                path = pack.path(self.sounds_dir)
                if not path.is_file():
                    print(f"[sfx] missing {path}", file=sys.stderr)
                    continue
                self._loaded[pack.id] = pygame.mixer.Sound(str(path))
            self._ready = bool(self._loaded)
        except Exception as exc:  # noqa: BLE001
            print(f"[sfx] init failed: {exc}", file=sys.stderr)
            self._ready = False
        return self._ready

    def play_id(self, sound_id: str, *, cut_others: bool = True) -> None:
        if not self.ensure():
            return
        sound = self._loaded.get(sound_id)
        if sound is None:
            return
        try:
            if cut_others:
                # Keep browse previews snappy (don't stack overlapping packs).
                for other in self._loaded.values():
                    other.stop()  # type: ignore[attr-defined]
            sound.play()  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001
            print(f"[sfx] play failed: {exc}", file=sys.stderr)

    def play_pack(self, pack: BuzzSound) -> None:
        self.play_id(pack.id)
