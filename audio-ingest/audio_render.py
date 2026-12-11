from pathlib import Path
from shutil import rmtree
from tempfile import mkdtemp
from typing import Annotated
import wave

from fastapi import APIRouter, HTTPException, Query, Request
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse

RATE = 48_000
SAMPLE_BYTES = 2
FRAMES_PER_MS = RATE // 1000


def _slice_wav(src: Path, dst: Path, start_ms: int, end_ms: int, max_seconds: int | None = None) -> None:
    start = start_ms * FRAMES_PER_MS
    end = end_ms * FRAMES_PER_MS
    try:
        with wave.open(str(src), "rb") as reference:
            if (reference.getnchannels(), reference.getsampwidth(), reference.getframerate()) != (1, SAMPLE_BYTES, RATE):
                raise HTTPException(422, "Expected mono 48 kHz PCM 16-bit reference WAV")
            if max_seconds is not None and reference.getnframes() > max_seconds * RATE:
                raise HTTPException(413, "Reference WAV exceeds the configured duration limit")
            if end > reference.getnframes():
                raise HTTPException(422, "end_ms exceeds reference duration")

            reference.setpos(start)
            with wave.open(str(dst), "wb") as clip:
                clip.setparams((1, SAMPLE_BYTES, RATE, end - start, "NONE", "not compressed"))
                remaining = end - start
                while remaining:
                    count = min(remaining, RATE)
                    chunk = reference.readframes(count)
                    if len(chunk) != count * SAMPLE_BYTES:
                        raise HTTPException(422, "Truncated reference WAV")
                    clip.writeframesraw(chunk)
                    remaining -= count
    except (wave.Error, EOFError, ValueError) as exc:
        raise HTTPException(422, "Unreadable or unsupported reference WAV") from exc


def create_render_router(max_seconds: int) -> APIRouter:
    router = APIRouter()
    # The reference is uncompressed PCM, so its upload limit is independent of
    # the original (possibly compressed) upload limit for /v1/normalize.
    max_wav_bytes = max_seconds * RATE * SAMPLE_BYTES + 1024 * 1024

    @router.post("/v1/render", response_class=FileResponse)
    async def render_clip(
        request: Request,
        start_ms: Annotated[int, Query(ge=0)],
        end_ms: Annotated[int, Query(gt=0)],
    ):
        if end_ms <= start_ms:
            raise HTTPException(422, "end_ms must be greater than start_ms")
        if end_ms > max_seconds * 1000:
            raise HTTPException(422, "end_ms exceeds the configured duration limit")
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/octet-stream":
            raise HTTPException(415, "Send raw WAV bytes as application/octet-stream")

        workdir = Path(mkdtemp(prefix="audio-render-"))
        src, dst = workdir / "reference.wav", workdir / "clip.wav"
        keep_output = False
        try:
            received = 0
            with src.open("wb") as stream:
                async for chunk in request.stream():
                    received += len(chunk)
                    if received > max_wav_bytes:
                        raise HTTPException(413, "Reference WAV exceeds the allowed upload size")
                    if chunk:
                        await run_in_threadpool(stream.write, chunk)

            await run_in_threadpool(_slice_wav, src, dst, start_ms, end_ms, max_seconds)
            src.unlink()
            response = FileResponse(
                dst,
                media_type="audio/wav",
                filename="clip.wav",
                headers={"X-Reference-Start-Ms": str(start_ms), "X-Reference-End-Ms": str(end_ms)},
                background=BackgroundTask(rmtree, workdir, ignore_errors=True),
            )
            keep_output = True
            return response
        finally:
            if not keep_output:
                rmtree(workdir, ignore_errors=True)

    return router
