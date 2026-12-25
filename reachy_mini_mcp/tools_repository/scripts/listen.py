"""Script for the listen tool.

Captures audio from the robot's mic array, transcribes it through the lobes
gateway's STT lane, and returns the text.

Flow:
1. SSH to the robot; ``arecord`` captures the XVF3800 array at 16 kHz stereo
   (the device requires 2 channels at 16 kHz — mono is rejected).
2. The WAV is fetched and downmixed to mono in memory (stdlib ``wave``).
3. POST multipart to the lobes STT endpoint (OpenAI-compatible
   ``/v1/audio/transcriptions``, Bearer auth).

Config (env-overridable):
    LISTEN_SSH_HOST       ssh target            (default: reachy)
    LISTEN_STT_URL         STT endpoint         (default: thor lobes gateway)
    LISTEN_STT_KEY_FILE    bearer key file      (default: ~/.config/opencode/gateway.key)
    LISTEN_STT_KEY         bearer key literal   (overrides the file)
    LISTEN_SAMPLE_RATE     capture rate in Hz   (default: 16000)
    LISTEN_MAX_SECONDS     capture cap          (default: 30)
    LISTEN_TMP_WAV         scratch WAV path on robot (default:
                           ~/.cache/reachy-mcp/mcp_listen.wav — a private
                           dir, not world-writable /tmp)
"""

import array
import asyncio
import io
import os
import shlex
import wave

_SSH_HOST = os.getenv("LISTEN_SSH_HOST", "reachy")
_STT_URL = os.getenv(
    "LISTEN_STT_URL",
    # The STT lane is tailnet-internal and serves plain HTTP by design (no TLS
    # listener on the robot side of the mesh), so S5332 is an accepted risk.
    "http://thor.tail0be7e0.ts.net:8000/v1/audio/transcriptions"  # NOSONAR
)
_KEY_FILE = os.getenv(
    "LISTEN_STT_KEY_FILE",
    os.path.expanduser("~/.config/opencode/gateway.key"),
)
_KEY = os.getenv("LISTEN_STT_KEY")
_RATE = int(os.getenv("LISTEN_SAMPLE_RATE", "16000"))
_MAX_SECONDS = int(os.getenv("LISTEN_MAX_SECONDS", "30"))
_TMP_WAV = os.getenv(
    "LISTEN_TMP_WAV", "/home/pollen/.cache/reachy-mcp/mcp_listen.wav"
)


def _api_key() -> str:
    if _KEY:
        return _KEY.strip()
    try:
        with open(_KEY_FILE, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _to_mono(wav_bytes: bytes) -> bytes:
    """Downmix multi-channel WAV to mono 16-bit, in memory.

    Samples are channel-interleaved: frame j lives at
    samples[n_ch*j : n_ch*j + n_ch]. Average per frame (the mean of
    n-channels values in [-32768, 32767] is always in range).
    """
    with wave.open(io.BytesIO(wav_bytes), "rb") as w:
        n_ch = w.getnchannels()
        n_fr = w.getnframes()
        sw = w.getsampwidth()
        sr = w.getframerate()
        frames = w.readframes(n_fr)
    if sw != 2:
        raise ValueError(f"unsupported sample width: {sw}")
    samples = array.array("h")
    samples.frombytes(frames)
    n_out = len(samples) // n_ch
    if n_ch > 1:
        mono = array.array(
            "h",
            [
                sum(samples[n_ch * j : n_ch * j + n_ch]) // n_ch
                for j in range(n_out)
            ],
        )
    else:
        mono = samples[:n_out]
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(mono.tobytes())
    return out.getvalue()


async def execute(_make_request, _create_head_pose, _tts_queue, params):
    """Execute the listen tool."""
    try:
        duration = int(params.get("duration") or 4)
    except (TypeError, ValueError):
        return {
            "status": "error",
            "message": "duration must be a whole number of seconds",
        }
    duration = max(1, min(duration, _MAX_SECONDS))
    stt_url = params.get("stt_url") or _STT_URL

    # 1) Capture on the robot.
    scratch_dir = shlex.quote(os.path.dirname(_TMP_WAV))
    cmd = (
        f"mkdir -p {scratch_dir} && "
        f"arecord -q -r {_RATE} -f S16_LE -c 2 -d {duration} "
        f"{shlex.quote(_TMP_WAV)}"
    )
    proc = await asyncio.create_subprocess_exec(
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", _SSH_HOST, cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _out, err = await asyncio.wait_for(
            proc.communicate(), timeout=duration + 25
        )
    except asyncio.TimeoutError:
        proc.kill()
        return {
            "status": "error",
            "message": f"capture timed out after {duration + 25}s",
        }
    if proc.returncode != 0:
        return {
            "status": "error",
            "message": "arecord failed (exit "
            f"{proc.returncode}): {err.decode(errors='replace')[-300:]}",
        }

    # 2) Fetch the WAV.
    fetch = await asyncio.create_subprocess_exec(
        "ssh", "-o", "BatchMode=yes", _SSH_HOST,
        f"cat {shlex.quote(_TMP_WAV)}",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        wav_bytes, _err = await asyncio.wait_for(fetch.communicate(), timeout=30)
    except asyncio.TimeoutError:
        fetch.kill()
        return {"status": "error", "message": "fetching the capture timed out"}
    if not wav_bytes:
        return {"status": "error", "message": "empty capture"}

    # 3) Downmix to mono, then transcribe.
    try:
        mono = _to_mono(wav_bytes)
    except Exception as exc:  # noqa: BLE001 - surface any WAV problem
        return {"status": "error", "message": f"WAV conversion failed: {exc}"}

    import httpx

    key = _api_key()
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(
                stt_url,
                headers=headers,
                files={"file": ("listen.wav", mono, "audio/wav")},
            )
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:  # noqa: BLE001 - surface any transport problem
        return {"status": "error", "message": f"STT request failed: {exc}"}

    return {
        "status": "success",
        "text": data.get("text", ""),
        "duration": duration,
        "stt_url": stt_url,
        "captured_bytes": len(wav_bytes),
    }
