"""A real loopback SFTP session, with ephemeral keys and exactly one readable file."""

import os
import socket
import threading
from contextlib import contextmanager

import pytest

from app.collect import Source, poll
from app.storage import Store

paramiko = pytest.importorskip("paramiko")


@contextmanager
def server(tmp_path, path):
    hostkey = paramiko.RSAKey.generate(2048)
    userkey = paramiko.RSAKey.generate(2048)
    userkey.write_private_key_file(str(tmp_path / "reader"))

    authenticated = threading.Event()

    class User(paramiko.ServerInterface):
        def check_auth_publickey(self, username, key):
            if username == "reader" and key == userkey:
                authenticated.set()
                return paramiko.AUTH_SUCCESSFUL
            return paramiko.AUTH_FAILED

        def check_channel_request(self, kind, chanid):
            return (
                paramiko.OPEN_SUCCEEDED
                if kind == "session"
                else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
            )

    class Handle(paramiko.SFTPHandle):
        def stat(self):
            return paramiko.SFTPAttributes.from_stat(os.fstat(self.readfile.fileno()))

    class Files(paramiko.SFTPServerInterface):
        def open(self, requested, flags, attr):
            if requested != "/remote/log" or flags != os.O_RDONLY:
                return paramiko.SFTP_PERMISSION_DENIED
            handle = Handle(flags)
            handle.readfile = path.open("rb")
            return handle

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(0.25)
        port = listener.getsockname()[1]
        done = threading.Event()

        def serve():
            while not done.is_set():
                try:
                    sock, _ = listener.accept()
                except TimeoutError:
                    continue
                with paramiko.Transport(sock) as transport:
                    transport.add_server_key(hostkey)
                    transport.set_subsystem_handler("sftp", paramiko.SFTPServer, Files)
                    try:
                        transport.start_server(server=User())
                    except (EOFError, ConnectionResetError):
                        # Rejecting a mismatched host key can close the socket
                        # before the listener returns from the handshake.
                        continue
                    while transport.is_active() and not done.wait(0.02):
                        pass

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            yield port, hostkey, authenticated
        finally:
            done.set()
            thread.join(timeout=3)


def test_read_only_sftp_with_pinning(tmp_path, monkeypatch):
    monkeypatch.setenv("LOGALISER_DB", str(tmp_path / "db"))
    store = Store()
    path = tmp_path / "application"
    path.write_text("ERROR disk full\n")
    known = tmp_path / "known"
    with server(tmp_path, path) as (port, key, authenticated):
        source = Source(
            name="remote",
            kind="sftp",
            host="127.0.0.1",
            username="reader",
            port=port,
            path="/remote/log",
            known_hosts=str(known),
            key_file=str(tmp_path / "reader"),
            start_at="beginning",
        )

        def pin(value):
            known.write_text(
                f"[127.0.0.1]:{port} {value.get_name()} {value.get_base64()}\n"
            )

        pin(paramiko.RSAKey.generate(2048))
        blocked = poll(store, source)
        assert blocked.status == "blocked" and not blocked.offset and not store.recent()
        assert "SSH verification" in blocked.detail
        assert not authenticated.is_set()
        pin(key)
        first = poll(store, source)
        assert authenticated.is_set()
        assert first.status == "analyzed" and first.events == 1 and first.last_report
        assert store.read(first.last_report).results[0].finding.category == "capacity"
        path.write_text("ERROR disk full\nWARN DNS lookup failed\n")
        second = poll(store, source)
        assert second.batches == 2 and second.events == 2
        assert store.read(second.last_report).origin.start_byte == first.offset
        assert poll(store, source).status == "waiting" and len(store.recent()) == 2
    store.engine.dispose()
