# QuizBuzz

Local macOS quiz for up to four **PS3 Buzz!** controllers. One host screen (pygame); players look at the TV/monitor and press the colored buttons.

## Requirements

- macOS with Python 3.10+
- Homebrew `hidapi` (recommended on Apple Silicon)
- PS3 Buzz wired USB hub (Sony / Namtai — VID `0x054C`, PID `0x1000`)

## Install

```bash
cd ~/Development/quiz-buzz
python3 -m venv .venv
source .venv/bin/activate
# HID + pygame native deps (needed when pip builds pygame from source, e.g. Python 3.14)
brew install hidapi sdl2 sdl2_ttf sdl2_image sdl2_mixer freetype
pip install -r requirements.txt
```

If `pygame.font` is missing after install, rebuild pygame once SDL2_ttf is present:

```bash
pip install --force-reinstall --no-cache-dir pygame
```

## Run

```bash
source .venv/bin/activate
python -m quiz_buzz
```

Useful flags:

```bash
python -m quiz_buzz --fullscreen
python -m quiz_buzz --limit 10
python -m quiz_buzz --questions data/questions.json
python -m quiz_buzz --window 1600x900
python -m quiz_buzz --tts --limit 5          # local Qwen3-TTS voice (see below)
```

## Button / answer mapping

JSON `correct` is an index into `choices[4]`, matching Buzz colors:

| Index | Color  | Buzz button |
|------:|--------|-------------|
| 0     | Blue   | Blue        |
| 1     | Orange | Orange      |
| 2     | Green  | Green       |
| 3     | Yellow | Yellow      |

**Menu / join / profile / vote**

| Control | Menu | Join | Profile (per stick) | In-game |
|---------|------|------|---------------------|---------|
| Orange | ← left | — | Previous call name | Orange answer |
| Blue | → right | — | Next call name | Blue answer |
| Green | — | — | Previous buzz sound | Green answer |
| Yellow | — | — | Next buzz sound | Yellow answer |
| Red | Select | Join this stick | Ready / unlock | — |

Flow: **Exit | Play** → **5s join** (red) → **profile setup** (split screen for 2–4 joiners: pick call name + buzz sound, then Ready) → **simultaneous vote** (15s, quiet `running-out-of-time` BGM) → **casino spin** (fast scramble → slow settle on the answer) → snarky host banter using call names → auto-next → final → red back to menu.

Call names: 10 fixed options (shuffled each match). Buzz sounds live in `data/buzz_sounds/`:

| Label | File |
|-------|------|
| Doorbell | `doorbell.mp3` |
| Raspberry | `raspberry.mp3` |
| Correct Chime | `correct-chime.mp3` |
| Uh-Oh | `uh-oh.mp3` |

Call name **and** buzz sound are unique across players (browsing skips taken options). Green/Yellow **previews** the pack while browsing; choosing an answer plays it again on vote.

## Keyboard fallback (no Buzz / testing)

| Key | Action |
|-----|--------|
| `←` / `O` | Menu left / previous call name |
| `→` / `B` | Menu right / next call name |
| Space / Enter | Select / Ready (active seat) |
| `1`–`4` | Join that seat, or select keyboard seat for profile/vote |
| `G` `Y` | Buzz sound browse (profile) or Green / Yellow vote |
| `F` | Toggle fullscreen |
| `Esc` / `Q` | Quit |

## Questions pack

Built-in pack: `data/questions.json`.

Each entry:

```json
{
  "question": "What is the capital of France?",
  "choices": ["Paris", "Lyon", "Marseille", "Nice"],
  "correct": 0
}
```

Replace or point `--questions` at your own pack. Keep four choices; `correct` must be `0`–`3`.

## macOS USB / HID notes

- The wired Buzz hub enumerates as a single HID device with four logical handsets.
- Input reports pack **20 button bits** (5 per controller) after two unused bytes. Bit order per handset: red, yellow, green, orange, blue.
- LED output uses HID SetReport. The device wants 7 bytes `00 | led0..led3 | 00 | 00`. On macOS hidapi strips a leading report-id `00`, so the working write is **8 bytes**:  
  `00 | 00 | led0 | led1 | led2 | led3 | 00 | 00`  
  (Missing that padding byte shifts every LED by one and leaves the 4th stick dark.) LEDs fade unless refreshed — QuizBuzz re-sends every ~15s.
- No special kext is required; IOHIDManager access via hidapi is enough.
- If the device is unplugged, the lobby status shows disconnected and will retry open.

## HID stack choice

Custom driver in `quiz_buzz/buzz_hid.py` using **hidapi** (not a Windows-only Buzz library, not pywinusb). pyusb is optional and unused by default (no libusb backend required).

## Local AI voice (optional)

QuizBuzz can read questions aloud with **Qwen3-TTS VoiceDesign** via MLX:

`mlx-community/Qwen3-TTS-12Hz-1.7B-VoiceDesign-bf16`

TTS runs in a **side process** so the pygame + Buzz loop stays responsive. WAVs are cached under `.tts_cache/` (or `QUIZBUZZ_TTS_CACHE`).

### Why a second Python?

The game venv may be Python 3.14 (pygame/hidapi). `mlx-audio` on this Mac runs under **Python 3.12** (e.g. `~/Development/mlx-audio-lab/.venv`). QuizBuzz auto-detects that interpreter, or you set `QUIZBUZZ_TTS_PYTHON`.

### Install TTS deps (once)

```bash
# Option A — reuse the existing lab venv (already set up on Sjoerd’s Mac):
#   /Users/sjolsthoorn/Development/mlx-audio-lab/.venv

# Option B — dedicated 3.12 venv:
python3.12 -m venv ~/Development/quiz-buzz-tts-venv
source ~/Development/quiz-buzz-tts-venv/bin/activate
pip install -r requirements-tts.txt
export QUIZBUZZ_TTS_PYTHON=~/Development/quiz-buzz-tts-venv/bin/python
```

First run downloads/loads the model from the Hugging Face cache (already present if you’ve used the lab).

### Run with voice

```bash
cd ~/Development/quiz-buzz
source .venv/bin/activate
python -m quiz_buzz --tts --limit 5
# or pin the interpreter:
python -m quiz_buzz --tts --tts-python /Users/sjolsthoorn/Development/mlx-audio-lab/.venv/bin/python
```

Without `--tts`, or if mlx-audio/model is missing, the quiz runs silently (status line explains why).

### What gets spoken

| Moment | Line |
|--------|------|
| Lobby | Short welcome |
| New question | `Question N. …` (choices stay on-screen only) |
| Reveal | Correct / Wrong / Time’s up |
| End | Final scores |

Reveal **stops** question playback before the short correct/wrong cue. Next questions are prefetched in the background.

Voice preset is a VoiceDesign instruct string (`--tts-voice` to override).

## Repo / remote

GitHub: [EmperorVagax/quiz-buzz](https://github.com/EmperorVagax/quiz-buzz)
