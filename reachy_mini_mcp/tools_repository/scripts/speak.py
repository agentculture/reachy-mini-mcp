"""Script for the speak tool.

Makes the robot speak text out loud through its own speaker:

1. Synthesize the text with Piper TTS *on the robot* (the daemon owns the
   robot's audio hardware, so synthesis happens there and playback goes
   through the daemon's audio backend).
2. Ask the daemon to play the resulting WAV: POST /api/media/play_sound.

Configuration (env-overridable, defaults suit the pollen@reachy setup):
    SPEAK_SSH_HOST        ssh target for the robot      (default: reachy)
    SPEAK_PIPER_BIN       piper executable on robot     (default: ~/.local/share/piper/venv/bin/piper)
    SPEAK_PIPER_MODEL     piper voice model on robot    (default: en_US-lessac-medium.onnx)
    SPEAK_TMP_WAV         scratch WAV path on robot    (default:
                         ~/.cache/reachy-mcp/mcp_speak.wav — a private
                         dir, not world-writable /tmp)
    SPEAK_MAX_CHARS       max text length              (default: 600)
    SPEAK_SYNTH_TIMEOUT   synthesis timeout, seconds   (default: 90)
"""

import asyncio
import os
import shlex

_SSH_HOST = os.getenv("SPEAK_SSH_HOST", "reachy")
_PIPER_BIN = os.getenv(
    "SPEAK_PIPER_BIN", "/home/pollen/.local/share/piper/venv/bin/piper"
)
_PIPER_MODEL = os.getenv(
    "SPEAK_PIPER_MODEL",
    "/home/pollen/.local/share/piper/models/en_US-lessac-medium.onnx",
)
_TMP_WAV = os.getenv(
    "SPEAK_TMP_WAV", "/home/pollen/.cache/reachy-mcp/mcp_speak.wav"
)
_MAX_CHARS = int(os.getenv("SPEAK_MAX_CHARS", "600"))
_SYNTH_TIMEOUT = float(os.getenv("SPEAK_SYNTH_TIMEOUT", "90"))


async def execute(make_request, _create_head_pose, _tts_queue, params):
    """Execute the speak tool."""
    text = (params.get("text") or "").strip()
    if not text:
        return {
            "status": "error",
            "message": "Parameter 'text' is required and must be non-empty.",
        }
    if len(text) > _MAX_CHARS:
        return {
            "status": "error",
            "message": f"Text too long: {len(text)} chars (max {_MAX_CHARS}).",
        }

    # 1) Synthesize on the robot with Piper.
    remote = " ".join(
        [
            f"mkdir -p {shlex.quote(os.path.dirname(_TMP_WAV))} &&",
            shlex.quote(_PIPER_BIN),
            "-m", shlex.quote(_PIPER_MODEL),
            "-f", shlex.quote(_TMP_WAV),
            "--", shlex.quote(text),
        ]
    )
    proc = await asyncio.create_subprocess_exec(
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", _SSH_HOST, remote,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _stdout, stderr = await asyncio.wait_for(
            proc.communicate(), timeout=_SYNTH_TIMEOUT
        )
    except asyncio.TimeoutError:
        proc.kill()
        return {
            "status": "error",
            "message": f"TTS synthesis timed out after {_SYNTH_TIMEOUT:.0f}s.",
        }
    if proc.returncode != 0:
        err = (stderr or b"").decode(errors="replace").strip()[-400:]
        return {
            "status": "error",
            "message": f"TTS synthesis failed (exit {proc.returncode}): {err}",
        }

    # 2) Have the daemon play the WAV through the robot's speaker.
    result = await make_request(
        "POST", "/api/media/play_sound", json_data={"file": _TMP_WAV}
    )
    if isinstance(result, dict) and result.get("status") == "failed":
        return {
            "status": "error",
            "message": f"play_sound failed: {result.get('error')}",
        }
    return {"status": "success", "spoken": text, "play_sound": result}
