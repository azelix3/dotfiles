"""Speech-to-text worker for Ask Claude (runs in ~/.local/share/macshell/stt, the faster-whisper venv).

Loads the Whisper model once, then for each line on stdin (path to a 16 kHz mono WAV) prints one
JSON line: {"text": "...", "language": "en"}. Everything stays on this computer."""
import json
import os
import sys
import wave

import numpy as np
from faster_whisper import WhisperModel

MODELS = os.path.expanduser("~/.local/share/macshell/stt-models")
model = WhisperModel(os.environ.get("MACSHELL_STT_MODEL", "small"), device="cpu", compute_type="int8",
                     download_root=MODELS, cpu_threads=min(8, os.cpu_count() or 4))
print(json.dumps({"ready": True}), flush=True)

for line in sys.stdin:
    path = line.strip()
    if not path:
        continue
    try:
        # our clips are 16 kHz mono 16-bit WAV: read them directly (no PyAV decoding)
        with wave.open(path) as w:
            audio = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
        audio -= audio.mean()  # remove the microphone's DC offset
        peak = float(abs(audio).max()) if audio.size else 0.0
        if 0 < peak < 0.5:
            audio *= min(0.5 / peak, 20.0)  # quiet mic: bring speech up to a normal level
        segments, info = model.transcribe(audio, beam_size=1, vad_filter=True,
                                          vad_parameters={"threshold": 0.35, "min_silence_duration_ms": 700},
                                          condition_on_previous_text=False)
        text = " ".join(s.text.strip() for s in segments).strip()
        print(json.dumps({"text": text, "language": info.language}), flush=True)
    except Exception as err:  # keep serving; report the failure for this one clip
        print(json.dumps({"text": "", "error": str(err)}), flush=True)
