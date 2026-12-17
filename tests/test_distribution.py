"""Check the installed component boundary and optional executable discovery."""

import json
from pathlib import Path
import shutil
import subprocess
import sys

from custom_components.iegeek.backend.live import local_probe_command


def test_component_only(tmp_path):
    source = Path(__file__).resolve().parents[1] / "custom_components" / "iegeek"
    destination = tmp_path / "custom_components" / "iegeek"
    shutil.copytree(source, destination, ignore=shutil.ignore_patterns("__pycache__"))
    assert json.loads((destination / "manifest.json").read_text())["domain"] == "iegeek"
    subprocess.run([sys.executable, "-I", "-c", """
import importlib, pathlib, sys
sys.path.insert(0, str(pathlib.Path.cwd()))
for module in pathlib.Path("custom_components/iegeek").rglob("*.py"):
    name = ".".join(module.with_suffix("").parts).removesuffix(".__init__")
    importlib.import_module(name)
assert "iegeek_backend" not in sys.modules
"""], cwd=tmp_path, check=True, timeout=60)


def test_executable_root_requires_opt_in(tmp_path, monkeypatch):
    data = tmp_path / "private"
    data.mkdir()
    python = tmp_path / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.touch()
    probe = tmp_path / "run_local_stream_probe.py"
    probe.touch()
    monkeypatch.delenv("IEGEEK_BACKEND_ROOT", raising=False)
    assert local_probe_command(data) is None
    monkeypatch.setenv("IEGEEK_BACKEND_ROOT", ".")
    assert local_probe_command(data) is None
    monkeypatch.setenv("IEGEEK_BACKEND_ROOT", str(tmp_path))
    assert local_probe_command(tmp_path / "other") is None
    assert local_probe_command(data) == (str(python), str(probe))


async def test_socket_setup(hass, monkeypatch, enable_custom_integrations):
    """Exercise the real client against a synthetic backend, including framing."""
    import asyncio
    import tempfile
    from pytest_socket import socket_allow_hosts
    from tests.test_integration import FixtureRouter, configure, entity_id

    monkeypatch.delenv("IEGEEK_BACKEND_ROOT", raising=False)
    socket_allow_hosts([], allow_unix_socket=True)
    router = FixtureRouter()
    requests = []

    async def respond(reader, writer):
        try:
            command = json.loads(await reader.readline())
            requests.append(command)
            response = router.request(None, command, 2)
            writer.write(json.dumps(response).encode() + b"\n")
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    # Keep the Unix socket path short even on deeply nested CI runners.
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)
        server = await asyncio.start_unix_server(respond, path / "camera_local_control.sock")
        async with server:
            entry = await configure(hass, path)
            assert {"status": True} in requests
            assert hass.states.get(entity_id(hass, entry, "sensor", "mode")).state == "dormancy"
            assert entry.runtime_data.probe_command is None
            assert await hass.config_entries.async_unload(entry.entry_id)


def test_release_metadata():
    """Keep versioned notes and any CI release tag aligned with HACS."""
    import os
    import re

    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / "custom_components/iegeek/manifest.json").read_text())
    version = manifest["version"]
    notes = (root / "CHANGELOG.md").read_text()
    assert re.fullmatch(r"\d+\.\d+\.\d+", version)
    assert next(line.split()[1] for line in notes.splitlines() if line.startswith("## ")) == version
    if os.getenv("GITHUB_REF_TYPE") == "tag":
        assert os.environ["GITHUB_REF_NAME"] == f"v{version}"
        assert "(unreleased)" not in notes.lower()
