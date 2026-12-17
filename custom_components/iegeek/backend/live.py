"""Launch the same-host media producer for an on-demand viewer."""

import asyncio
from contextlib import asynccontextmanager, suppress
import os
from pathlib import Path
import signal


def local_probe_command(private: Path) -> tuple[str, ...] | None:
    """Find the installed media launcher for the backend data directory."""
    configured = os.environ.get("IEGEEK_BACKEND_ROOT")
    if not configured or not Path(configured).is_absolute():
        return None
    root = Path(configured).resolve()
    interpreter = root / ".venv/bin/python"
    probe = root / "run_local_stream_probe.py"
    if private.resolve() != (root / "private").resolve():
        return None
    if not interpreter.is_file() or not probe.is_file():
        return None
    return str(interpreter), str(probe)


def live_capture_command(private: Path) -> tuple[str, ...] | None:
    if command := local_probe_command(private):
        return (*command, "--local-turn", "--mpegts-stdout", "--duration", "180")
    return None


@asynccontextmanager
async def open_live_capture(command: tuple[str, ...]):
    """Own one child and stop it when the consumer is done."""
    async with open_media_process(command, stdout=asyncio.subprocess.PIPE) as process:
        yield process.stdout


@asynccontextmanager
async def open_media_process(command, *, stdin=None, stdout=asyncio.subprocess.DEVNULL):
    process = await asyncio.create_subprocess_exec(
        *command, stdin=stdin, stdout=stdout, stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        yield process
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.terminate()
            try:
                await asyncio.wait_for(process.communicate(), timeout=7)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                await process.communicate()


async def capture_jpeg(command: tuple[str, ...]) -> bytes:
    """Decode a single video frame in memory from the locked live producer."""
    decoder = (
        "ffmpeg", "-nostdin", "-v", "error", "-analyzeduration", "1000000",
        "-probesize", "65536", "-f", "mpegts", "-i", "pipe:0",
        "-map", "0:v:0", "-frames:v", "1", "-q:v", "3", "-c:v", "mjpeg",
        "-f", "image2pipe", "pipe:1",
    )
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "rb") as source, os.fdopen(write_fd, "wb") as sink:
        async with open_media_process(decoder, stdin=source, stdout=asyncio.subprocess.PIPE) as ffmpeg:
            source.close()
            async with open_media_process(
                (*command, "--local-turn", "--mpegts-stdout", "--duration", "105"), stdout=sink,
            ):
                sink.close()
                async with asyncio.timeout(100):
                    image, _ = await ffmpeg.communicate()
                if ffmpeg.returncode or not image.startswith(b"\xff\xd8") or not image.endswith(b"\xff\xd9"):
                    raise OSError("No complete JPEG received")
                return image
