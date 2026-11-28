"""
PS3 Buzz! USB HID driver for macOS (and other platforms with hidapi).

Device: Sony / Namtai wired Buzz hub
  VID 0x054C  PID 0x1000

One USB device exposes four handsets. Each handset has:
  - Red   → buzzer (lock-in), not an answer
  - Blue  → answer index 0
  - Orange → answer index 1
  - Green → answer index 2
  - Yellow → answer index 3

Input report (HID, no report ID in descriptor; hidapi may prepend 0x00):
  bytes 0–1: unused axis placeholders
  bits starting at byte 2: 20 button bits (5 per controller), then 4 pad bits

Per-controller bit order (USB Host Shield / Linux hid-sony):
  bit 0 red, 1 yellow, 2 green, 3 orange, 4 blue

Output report (7 HID fields per Linux hid-sony / USB Host Shield):
  [0x00, led0, led1, led2, led3, 0x00, 0x00]

On macOS, hidapi strips a leading report-id byte when it is 0x00, so we write
8 bytes to the device API:
  [0x00, 0x00, led0, led1, led2, led3, 0x00, 0x00]
  ^rid  ^pad  ^---- four handset LEDs ----^

Writing without that padding byte shifts LEDs by one and leaves the 4th dark.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

try:
    import hid
except ImportError:  # pragma: no cover
    hid = None  # type: ignore

SONY_VID = 0x054C
BUZZ_PID = 0x1000

# Answer color → choice index (matches JSON `correct` and on-screen order)
COLOR_TO_ANSWER = {
    "blue": 0,
    "orange": 1,
    "green": 2,
    "yellow": 3,
}
ANSWER_TO_COLOR = {v: k for k, v in COLOR_TO_ANSWER.items()}

# Bit index within each controller's 5-bit group
_BTN_RED = 0
_BTN_YELLOW = 1
_BTN_GREEN = 2
_BTN_ORANGE = 3
_BTN_BLUE = 4

_ANSWER_BITS = {
    _BTN_BLUE: 0,
    _BTN_ORANGE: 1,
    _BTN_GREEN: 2,
    _BTN_YELLOW: 3,
}


@dataclass(frozen=True)
class BuzzEvent:
    """Edge-triggered button event from one handset."""

    controller: int  # 0–3
    kind: str  # "buzz" | "answer"
    answer: int | None = None  # 0–3 when kind == "answer"


@dataclass
class ControllerState:
    red: bool = False
    blue: bool = False
    orange: bool = False
    green: bool = False
    yellow: bool = False

    def any_pressed(self) -> bool:
        return self.red or self.blue or self.orange or self.green or self.yellow


def parse_button_bits(data: bytes | bytearray | list[int]) -> list[ControllerState]:
    """Parse a raw HID input report into four controller states."""
    buf = bytes(data)
    # hidapi on macOS often prepends report id 0x00
    if len(buf) >= 6 and buf[0] == 0x00:
        payload = buf[1:]
    else:
        payload = buf

    if len(payload) < 5:
        return [ControllerState() for _ in range(4)]

    # 20 button bits packed little-endian starting at byte 2
    bitfield = payload[2] | (payload[3] << 8) | (payload[4] << 16)
    states: list[ControllerState] = []
    for controller in range(4):
        base = controller * 5
        bits = (bitfield >> base) & 0x1F
        states.append(
            ControllerState(
                red=bool(bits & (1 << _BTN_RED)),
                yellow=bool(bits & (1 << _BTN_YELLOW)),
                green=bool(bits & (1 << _BTN_GREEN)),
                orange=bool(bits & (1 << _BTN_ORANGE)),
                blue=bool(bits & (1 << _BTN_BLUE)),
            )
        )
    return states


def edges_from_states(
    prev: list[ControllerState],
    curr: list[ControllerState],
) -> list[BuzzEvent]:
    """Emit press edges (not holds) for buzz + answer buttons."""
    events: list[BuzzEvent] = []
    for i, (p, c) in enumerate(zip(prev, curr)):
        if c.red and not p.red:
            events.append(BuzzEvent(controller=i, kind="buzz"))
        for bit, answer in _ANSWER_BITS.items():
            name = {0: "red", 1: "yellow", 2: "green", 3: "orange", 4: "blue"}[bit]
            if getattr(c, name) and not getattr(p, name):
                events.append(BuzzEvent(controller=i, kind="answer", answer=answer))
    return events


class BuzzDevice:
    """Thin hidapi wrapper around the Buzz hub."""

    def __init__(self) -> None:
        self._dev = None
        self._prev = [ControllerState() for _ in range(4)]
        self._leds = [False, False, False, False]
        self.connected = False
        self.last_error: str | None = None

    @staticmethod
    def enumerate() -> list[dict]:
        if hid is None:
            return []
        return [d for d in hid.enumerate(SONY_VID, BUZZ_PID)]

    def open(self) -> bool:
        self.close()
        if hid is None:
            self.last_error = "hidapi not installed"
            return False
        devices = self.enumerate()
        if not devices:
            self.last_error = "No Buzz device (VID 0x054C PID 0x1000)"
            return False
        try:
            dev = hid.device()
            dev.open_path(devices[0]["path"])
            dev.set_nonblocking(True)
            self._dev = dev
            self.connected = True
            self.last_error = None
            self._prev = [ControllerState() for _ in range(4)]
            self.set_leds(False, False, False, False, force=True)
            return True
        except Exception as exc:  # noqa: BLE001 — surface to UI
            self.last_error = str(exc)
            self._dev = None
            self.connected = False
            return False

    def close(self) -> None:
        if self._dev is not None:
            try:
                self.set_leds(False, False, False, False, force=True)
            except Exception:  # noqa: BLE001
                pass
            try:
                self._dev.close()
            except Exception:  # noqa: BLE001
                pass
        self._dev = None
        self.connected = False

    def set_leds(self, *states: bool, force: bool = False) -> None:
        """Set the four red handset LEDs (True = on). Skips write if unchanged."""
        leds = [bool(x) for x in (list(states[:4]) + [False] * 4)[:4]]
        if not force and leds == self._leds and self.connected:
            return
        self._leds = leds
        self._write_leds()

    def light_only(self, controller: int | None) -> None:
        leds = [False, False, False, False]
        if controller is not None and 0 <= controller < 4:
            leds[controller] = True
        self.set_leds(*leds)

    def refresh_leds(self) -> None:
        """Re-send LED state (Buzz LEDs time out without periodic refresh)."""
        if self.connected:
            self.set_leds(*self._leds, force=True)

    def _write_leds(self) -> None:
        if self._dev is None:
            return
        # 7-byte Buzz output: [0x00, L0, L1, L2, L3, 0, 0].
        # hidapi on macOS strips a leading report-id 0x00, so prepend one extra 0x00.
        report = bytes(
            [
                0x00,  # hidapi report id (stripped on macOS)
                0x00,  # device output field 0 (padding)
                0xFF if self._leds[0] else 0x00,
                0xFF if self._leds[1] else 0x00,
                0xFF if self._leds[2] else 0x00,
                0xFF if self._leds[3] else 0x00,
                0x00,
                0x00,
            ]
        )
        try:
            written = self._dev.write(report)
            if written < 0:
                self.last_error = self._dev.error() or "LED write failed"
                self._drop_device()
        except (OSError, IOError, ValueError) as exc:
            self.last_error = f"Buzz LED error: {exc}"
            self._drop_device()
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)

    def poll(self) -> list[BuzzEvent]:
        """Read pending HID reports and return edge events.

        USB unplug / IO errors mark the device disconnected so the host can reopen.
        """
        if self._dev is None:
            return []
        events: list[BuzzEvent] = []
        try:
            for _ in range(32):
                data = self._dev.read(64)
                if not data:
                    break
                curr = parse_button_bits(data)
                events.extend(edges_from_states(self._prev, curr))
                self._prev = curr
        except (OSError, IOError, ValueError) as exc:
            self.last_error = f"Buzz read error: {exc}"
            self._drop_device()
        return events

    def _drop_device(self) -> None:
        """Release a broken handle without clearing last_error."""
        dev = self._dev
        self._dev = None
        self.connected = False
        self._prev = [ControllerState() for _ in range(4)]
        if dev is not None:
            try:
                dev.close()
            except Exception:  # noqa: BLE001
                pass

    def snapshot(self) -> list[ControllerState]:
        return list(self._prev)


def describe_connection() -> str:
    devices = BuzzDevice.enumerate()
    if not devices:
        return "Buzz: not connected"
    d = devices[0]
    product = d.get("product_string") or "Buzz"
    mfg = d.get("manufacturer_string") or "?"
    return f"Buzz: connected ({mfg} {product}, 4 handsets)"
