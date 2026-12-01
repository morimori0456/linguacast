"""Remote faster-whisper worker, installed on Jetson Thor and invoked over SSH."""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any


def transcribe(audio: Path, model_name: str) -> dict[str, Any]:
    # Keep the recognition behavior in sync with app.py. Only device and compute
    # precision change: the model, language, VAD, beam width, and word timings stay.
    from faster_whisper import WhisperModel

    model = WhisperModel(model_name, device="cuda", compute_type="float16")
    segments, info = model.transcribe(
        str(audio),
        language="en",
        word_timestamps=True,
        vad_filter=True,
        beam_size=5,
    )
    result = []
    for segment in segments:
        words = [
            {"start": round(word.start, 3), "end": round(word.end, 3), "word": word.word.strip()}
            for word in (segment.words or [])
        ]
        result.append({
            "start": round(segment.start, 3),
            "end": round(segment.end, 3),
            "text": segment.text,
            "words": words,
        })
    return {
        "segments": result,
        "language": getattr(info, "language", "en"),
        "duration": getattr(info, "duration", None),
    }


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) != 2:
        print(json.dumps({"ok": False, "error": "Usage: thor_transcribe.py AUDIO MODEL"}))
        return 2
    audio = Path(args[0])
    if not re.fullmatch(r"/workspace/linguacast-transfers/linguacast-[0-9a-f]{32}(?:\.[A-Za-z0-9]{1,8})?", str(audio)):
        print(json.dumps({"ok": False, "error": "Audio path must be a mounted LinguaCast transfer"}))
        return 2
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", args[1]):
        print(json.dumps({"ok": False, "error": "Invalid model name"}))
        return 2
    try:
        # Prefer an already converted CTranslate2 model on the mounted work tree.
        # HF_HOME is also persistent for first-time downloads or other model names.
        model_dir = Path(os.environ.get("THOR_CONTAINER_MODEL_DIR", "/workspace/linguacast-env/models"))
        local_model = model_dir / args[1]
        transcript = transcribe(audio, str(local_model) if local_model.is_dir() else args[1])
        print(json.dumps({"ok": True, "transcript": transcript}, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)[:500]}, ensure_ascii=False))
        return 1
    finally:
        try:
            audio.unlink(missing_ok=True)
        except OSError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
