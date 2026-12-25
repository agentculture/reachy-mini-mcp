"""Script for the get_camera_frame tool.

Captures one frame from the robot's camera and saves it locally so it can be
inspected (the result carries the absolute path).

The robot's camera is a Raspberry Pi CSI device (unicam/IMX708), so capture
goes through libcamera's ``rpicam-still`` over SSH — plain V4L2 (v4l2src)
does not work on this sensor. The daemon keeps its media hardware released
by default, so libcamera can use the camera directly; if a capture fails
because the device is busy, release it first with POST /api/media/release.

Config (env-overridable):
    CAMERA_SSH_HOST    ssh target             (default: reachy)
    CAMERA_TMP_JPG     scratch path on robot  (default:
                       ~/.cache/reachy-mcp/mcp_frame.jpg — a private dir,
                       not world-writable /tmp)
    CAMERA_SAVE_DIR     local dir for frames   (default: platform tempdir)
"""

import asyncio
import os
import shlex
import tempfile
import time

_SSH_HOST = os.getenv("CAMERA_SSH_HOST", "reachy")
_TMP_JPG = os.getenv(
    "CAMERA_TMP_JPG", "/home/pollen/.cache/reachy-mcp/mcp_frame.jpg"
)
_SAVE_DIR = os.getenv("CAMERA_SAVE_DIR", "")


def _write_frame(path: str, data: bytes) -> None:
    """Write the captured JPEG locally (sync helper; runs in a worker
    thread so the event loop is never blocked by file I/O)."""
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


async def execute(_make_request, _create_head_pose, _tts_queue, params):
    """Execute the get_camera_frame tool."""
    try:
        width = int(params.get("width") or 1280)
        height = int(params.get("height") or 720)
        quality = int(params.get("quality") or 85)
    except (TypeError, ValueError):
        return {
            "status": "error",
            "message": "width/height/quality must be whole numbers",
        }

    save_path = params.get("save_path")
    if not save_path:
        base = _SAVE_DIR or tempfile.gettempdir()
        save_path = os.path.join(base, f"reachy_frame_{int(time.time())}.jpg")

    # 1) Capture on the robot with rpicam-still (libcamera).
    scratch_dir = shlex.quote(os.path.dirname(_TMP_JPG))
    cmd = (
        f"mkdir -p {scratch_dir} && "
        f"rpicam-still -o {shlex.quote(_TMP_JPG)} --width {width} "
        f"--height {height} --quality {quality} --timeout 800"
    )
    proc = await asyncio.create_subprocess_exec(
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", _SSH_HOST, cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _out, err = await asyncio.wait_for(proc.communicate(), timeout=40)
    except asyncio.TimeoutError:
        proc.kill()
        return {"status": "error", "message": "camera capture timed out (40s)"}
    if proc.returncode != 0:
        return {
            "status": "error",
            "message": "rpicam-still failed (exit "
            f"{proc.returncode}): {err.decode(errors='replace')[-300:]}. "
            "If the camera is busy, the daemon may need "
            "POST /api/media/release first.",
        }

    # 2) Fetch the JPEG.
    fetch = await asyncio.create_subprocess_exec(
        "ssh", "-o", "BatchMode=yes", _SSH_HOST,
        f"cat {shlex.quote(_TMP_JPG)}",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        jpg, _err = await asyncio.wait_for(fetch.communicate(), timeout=30)
    except asyncio.TimeoutError:
        fetch.kill()
        return {"status": "error", "message": "fetching the frame timed out"}
    if not jpg or not jpg.startswith(b"\xff\xd8"):
        return {"status": "error", "message": "captured data is not a JPEG"}

    # 3) Save locally (in a worker thread — see _write_frame).
    await asyncio.to_thread(_write_frame, save_path, jpg)
    return {
        "status": "success",
        "path": os.path.abspath(save_path),
        "width": width,
        "height": height,
        "bytes": len(jpg),
    }
