"""db/client.py: a server that stops answering behind a live socket (pooler up, database gone) must not hang a job."""

import socket
import threading
import time
from urllib.parse import urlsplit

import psycopg
import pytest
from scrooner_pipeline.db import client


class BlackHoleProxy:
    """TCP proxy that can stop forwarding while keeping both sockets open."""

    def __init__(self, host: str, port: int):
        self.target = (host, port)
        self.silent = threading.Event()
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen()
        self.port = self.server.getsockname()[1]
        self.open: list[socket.socket] = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                down, _ = self.server.accept()
            except OSError:
                return
            up = socket.create_connection(self.target)
            self.open += [down, up]
            for a, b in ((down, up), (up, down)):
                threading.Thread(target=self._pump, args=(a, b), daemon=True).start()

    def _pump(self, a, b):
        try:
            while data := a.recv(65536):
                if not self.silent.is_set():
                    b.sendall(data)
        except OSError:
            pass

    def close(self):
        for s in [self.server, *self.open]:
            s.close()


@pytest.fixture
def proxied(isolated_database_url):
    parts = urlsplit(isolated_database_url)
    proxy = BlackHoleProxy(parts.hostname, parts.port or 5432)
    userinfo = parts.netloc.rsplit("@", 1)[0] + "@" if "@" in parts.netloc else ""
    url = parts._replace(netloc=f"{userinfo}127.0.0.1:{proxy.port}").geturl()
    yield proxy, url + ("&" if "?" in url else "?") + "sslmode=disable&gssencmode=disable"
    proxy.close()


def test_a_server_gone_silent_raises_at_the_client_deadline(proxied):
    """Mutation: connect with psycopg.Connection, or drop the deadline check -> the query never returns (the thread is
    still alive after 15 s)."""
    proxy, url = proxied
    conn = client.open_connection(url, deadline_s=2, autocommit=True)
    assert conn.execute("select 1").fetchone()[0] == 1
    proxy.silent.set()
    result: list = []

    def run():
        try:
            conn.execute("select 1")
        except BaseException as e:  # noqa: BLE001
            result.append(e)

    t = threading.Thread(target=run, daemon=True)
    started = time.monotonic()
    t.start()
    t.join(15)
    assert not t.is_alive()
    assert isinstance(result[0], client.ClientDeadlineExceeded)
    assert isinstance(result[0], psycopg.OperationalError) and conn.closed
    assert 1.5 <= time.monotonic() - started < 10


def test_a_statement_inside_the_deadline_is_not_touched(isolated_database_url):
    with client.open_connection(isolated_database_url, deadline_s=5) as conn:
        assert conn.execute("select pg_sleep(1), 7").fetchone()[1] == 7


def test_the_factory_adds_keepalives_and_the_deadline(monkeypatch):
    seen = {}

    class Fake:
        pass

    monkeypatch.setattr(
        client.DeadlineConnection,
        "connect",
        classmethod(lambda cls, url, **k: seen.update(url=url, **k) or Fake()),
    )
    monkeypatch.delenv(client.DEADLINE_ENV, raising=False)
    conn = client.open_connection("postgresql://u:p@h:5432/d", autocommit=True)
    assert "tcp_user_timeout=120000" in seen["url"] and seen["autocommit"] is True
    assert conn.client_deadline_s == client.CLIENT_DEADLINE_S
    monkeypatch.setenv(client.DEADLINE_ENV, "90")
    assert client.open_connection("postgresql://h/d").client_deadline_s == 90
