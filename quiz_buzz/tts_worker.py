"""
Persistent TTS worker for QuizBuzz (run under Python 3.12 + mlx-audio).

Protocol (JSON lines on stdin/stdout):
  → {"cmd":"ping"}
  ← {"ok":true,"pong":true}
  → {"cmd":"synthesize","text":"...","instruct":"...","out":"/path/out.wav","language":"English","temperature":0.25}
  ← {"ok":true,"path":"...","seconds":1.23,"cached":false}
  → {"cmd":"quit"}
  ← {"ok":true,"bye":true}

stderr is for logs; only JSON lines on stdout.
"""

from __future__ import annotations

import json
import sys
import time
import traceback
from pathlib import Path


DEFAULT_MODEL = "mlx-community/Qwen3-TTS-12Hz-1.7B-VoiceDesign-bf16"
DEFAULT_INSTRUCT = (
    "A clear, warm quiz-show host voice, medium pitch, confident and friendly, "
    "speaking British English."
)
# VoiceDesign samples a voice each call; keep this low for a steadier host.
DEFAULT_TEMPERATURE = 0.25
DEFAULT_TOP_K = 20
DEFAULT_TOP_P = 0.85


def _reply(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def main() -> int:
    model_id = DEFAULT_MODEL
    for arg in sys.argv[1:]:
        if arg.startswith("--model="):
            model_id = arg.split("=", 1)[1]

    try:
        from mlx_audio.tts.utils import load_model
        import numpy as np
        import soundfile as sf
    except Exception as exc:  # noqa: BLE001
        _reply({"ok": False, "error": f"import failed: {exc}"})
        return 1

    print(f"[tts_worker] loading {model_id} …", file=sys.stderr, flush=True)
    t0 = time.time()
    # mlx-audio / transformers may print progress on stdout — keep the
    # JSON protocol clean by redirecting stdout during load + generate.
    real_stdout = sys.stdout
    sys.stdout = sys.stderr
    try:
        try:
            model = load_model(model_id)
        except Exception as exc:  # noqa: BLE001
            sys.stdout = real_stdout
            _reply({"ok": False, "error": f"load failed: {exc}"})
            return 1
    finally:
        sys.stdout = real_stdout
    print(f"[tts_worker] ready in {time.time() - t0:.1f}s sr={model.sample_rate}", file=sys.stderr, flush=True)
    _reply({"ok": True, "ready": True, "sample_rate": int(model.sample_rate), "model": model_id})

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            _reply({"ok": False, "error": f"bad json: {exc}"})
            continue

        cmd = req.get("cmd")
        if cmd == "ping":
            _reply({"ok": True, "pong": True})
            continue
        if cmd == "quit":
            _reply({"ok": True, "bye": True})
            return 0
        if cmd != "synthesize":
            _reply({"ok": False, "error": f"unknown cmd: {cmd}"})
            continue

        text = (req.get("text") or "").strip()
        out = Path(req.get("out") or "")
        instruct = (req.get("instruct") or DEFAULT_INSTRUCT).strip()
        language = req.get("language") or "English"
        temperature = float(req.get("temperature", DEFAULT_TEMPERATURE))
        top_k = int(req.get("top_k", DEFAULT_TOP_K))
        top_p = float(req.get("top_p", DEFAULT_TOP_P))
        if not text or not out:
            _reply({"ok": False, "error": "text and out required"})
            continue

        if out.exists() and out.stat().st_size > 0 and not req.get("force"):
            _reply({"ok": True, "path": str(out), "cached": True})
            continue

        real_stdout = sys.stdout
        sys.stdout = sys.stderr
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            t1 = time.time()
            results = list(
                model.generate_voice_design(
                    text=text,
                    language=language,
                    instruct=instruct,
                    temperature=temperature,
                    top_k=top_k,
                    top_p=top_p,
                )
            )
            if not results:
                sys.stdout = real_stdout
                _reply({"ok": False, "error": "empty generation"})
                continue
            audio = np.array(results[0].audio, dtype=np.float32)
            # Keep a .wav suffix so soundfile can infer format.
            tmp = out.with_name(out.stem + ".partial.wav")
            sf.write(str(tmp), audio, int(model.sample_rate))
            tmp.replace(out)
            sys.stdout = real_stdout
            _reply(
                {
                    "ok": True,
                    "path": str(out),
                    "cached": False,
                    "seconds": round(time.time() - t1, 3),
                    "duration": round(float(len(audio)) / float(model.sample_rate), 3),
                }
            )
        except Exception as exc:  # noqa: BLE001
            sys.stdout = real_stdout
            traceback.print_exc(file=sys.stderr)
            _reply({"ok": False, "error": str(exc)})
        finally:
            sys.stdout = real_stdout

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
