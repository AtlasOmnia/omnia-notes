import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import harness  # noqa: E402


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError("Network forbidden in bridge fixtures")
    monkeypatch.setattr(socket.socket, "connect", denied)
    monkeypatch.setattr(socket, "create_connection", denied)


@pytest.fixture
def env(tmp_path, monkeypatch):
    world = harness.World(tmp_path)
    harness.environment(monkeypatch, world)
    client, notes_api, package = harness.build_app(world)
    with client:
        yield world, client, notes_api, package
