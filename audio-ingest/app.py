import asyncio
import json
import os
import wave
from pathlib import Path
from shutil import rmtree, which
from tempfile import mkdtemp
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Query, Request, status
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse

from audio_render import _slice_wav, create_render_router

app = FastAPI(title="Audio Ingest")
RATE = 48_000
CONFIG_PATH = Path(os.environ.get("AUDIO_CONFIG_PATH", "/app/config/limits.json"))
REFERENCE_DIR = Path(os.environ.get("AUDIO_REFERENCE_DIR", "/data/references"))
limits = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def positive_int(name: str, default=None) -> int:
    value = limits.get(name, default)
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


MAX_MINUTES = positive_int("max_minutes")
MAX_UPLOAD_MIB = positive_int("max_upload_mib")
FFMPEG_TIMEOUT = positive_int("ffmpeg_timeout_seconds", 300)
MAX_SECONDS = MAX_MINUTES * 60
MAX_BYTES = MAX_UPLOAD_MIB * 1024 * 1024
app.include_router(create_render_router(MAX_SECONDS))


@app.get("/healthz")
async def health():
    if not which("ffmpeg"):
        raise HTTPException(503, "FFmpeg is unavailable")
    if not REFERENCE_DIR.is_dir() or not os.access(REFERENCE_DIR, os.W_OK | os.X_OK):
        raise HTTPException(503, "Reference directory is not writable")
    return {"status": "ok", "service": "audio-ingest"}


def require_audio_body(request: Request) -> None:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/octet-stream":
        raise HTTPException(415, "Send raw audio bytes as application/octet-stream")


async def normalize_into(request: Request, workdir: Path) -> tuple[Path, int]:
    src, dst = workdir / "input", workdir / "reference.wav"
    received = 0
    with src.open("wb") as stream:
        async for chunk in request.stream():
            received += len(chunk)
            if received > MAX_BYTES:
                raise HTTPException(413, f"Input exceeds {MAX_UPLOAD_MIB} MiB")
            if chunk:
                await run_in_threadpool(stream.write, chunk)
    if not received:
        raise HTTPException(422, "Empty audio input")

    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror",
        "-protocol_whitelist", "file",
        "-format_whitelist", "wav,mp3,flac,ogg,mov,matroska,aac,amr",
        "-i", str(src), "-map", "0:a:0", "-map_metadata", "-1",
        "-t", str(MAX_SECONDS + 1), "-ac", "1", "-ar", str(RATE),
        "-c:a", "pcm_s16le", str(dst),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        exit_code = await asyncio.wait_for(proc.wait(), timeout=FFMPEG_TIMEOUT)
    except asyncio.TimeoutError:
        raise HTTPException(504, "FFmpeg timed out") from None
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
    if exit_code != 0:
        raise HTTPException(422, "Unreadable or unsupported audio input")

    with wave.open(str(dst), "rb") as output:
        frames = output.getnframes()
    if not frames:
        raise HTTPException(422, "Input contains no decodable audio")
    if frames > MAX_SECONDS * RATE:
        raise HTTPException(413, f"Audio exceeds {MAX_MINUTES} minutes")
    src.unlink()
    return dst, frames


@app.post("/v1/normalize", response_class=FileResponse)
async def normalize(request: Request):
    require_audio_body(request)
    workdir = Path(mkdtemp(prefix="audio-ingest-"))
    keep_output = False
    try:
        dst, _ = await normalize_into(request, workdir)
        response = FileResponse(
            dst, media_type="audio/wav", filename="reference.wav",
            background=BackgroundTask(rmtree, workdir, ignore_errors=True),
        )
        keep_output = True
        return response
    finally:
        if not keep_output:
            rmtree(workdir, ignore_errors=True)


@app.post("/v1/references", status_code=status.HTTP_201_CREATED)
async def create_reference(request: Request):
    require_audio_body(request)
    # Work on the same filesystem so a reference only becomes visible once complete.
    workdir = Path(mkdtemp(prefix=".reference-work-", dir=REFERENCE_DIR))
    try:
        dst, frames = await normalize_into(request, workdir)
        reference_id = uuid4()
        dst.replace(REFERENCE_DIR / f"{reference_id}.wav")
        return {"reference_id": str(reference_id), "duration_ms": frames * 1000 // RATE}
    finally:
        rmtree(workdir, ignore_errors=True)


@app.post("/v1/references/{reference_id}/render", response_class=FileResponse)
async def render_reference(
    reference_id: UUID,
    start_ms: Annotated[int, Query(ge=0)],
    end_ms: Annotated[int, Query(gt=0)],
):
    if end_ms <= start_ms:
        raise HTTPException(422, "end_ms must be greater than start_ms")
    src = REFERENCE_DIR / f"{reference_id}.wav"
    if not src.is_file():
        raise HTTPException(404, "Reference not found")

    workdir = Path(mkdtemp(prefix="audio-reference-render-"))
    dst = workdir / "clip.wav"
    keep_output = False
    try:
        # Existing references remain usable if max_minutes is later reduced.
        # _slice_wav still checks end_ms against the actual number of frames.
        await run_in_threadpool(_slice_wav, src, dst, start_ms, end_ms)
        response = FileResponse(
            dst, media_type="audio/wav", filename="clip.wav",
            headers={"X-Reference-Start-Ms": str(start_ms), "X-Reference-End-Ms": str(end_ms)},
            background=BackgroundTask(rmtree, workdir, ignore_errors=True),
        )
        keep_output = True
        return response
    finally:
        if not keep_output:
            rmtree(workdir, ignore_errors=True)
