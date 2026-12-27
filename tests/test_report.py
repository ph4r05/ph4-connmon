import socket
import threading

import pytest

from ph4connmon.conn import ConnectionMonit
from ph4connmon.report import conn_line, summary_line


def conn(name="nas", app="ssh", host="127.0.0.1", **check_res):
    return {"name": name, "host": host, "port": 22, "type": "ssh", "app": app, "check_res": check_res}


UP = conn(open=True)
UP["check_res"]["app"] = "SSH-2.0"
DOWN = conn(name="web", open=False)
SILENT = conn(name="pi", open=True)


def test_lines():
    assert conn_line(UP) == "✅ nas - 0.00s (ssh :22)"
    assert conn_line(DOWN) == "❌ web - DOWN (ssh :22)"
    assert conn_line(DOWN, optional=True) == "⚪ web - not connected (ssh :22)"
    assert conn_line(SILENT) == "⚠️ pi - tunnel is up, but ssh does not answer (ssh :22)"


def test_summary():
    assert summary_line([UP]) == "✅ Connection OK"
    assert summary_line([UP, SILENT]) == "⚠️ 1 of 2 connections with a problem: pi"
    assert summary_line([UP, SILENT, DOWN]) == "❌ 2 of 3 connections with a problem: pi, web"


@pytest.mark.parametrize(
    "reply, expected",
    [
        (b"HTTP/1.1 400 Bad Request\r\n", True),
        (b"\x15\x03\x01\x00\x02\x02\x46", True),
        (b"SSH-2.0-x", False),
        (b"", False),
    ],
)
def test_web_check(reply, expected):
    server = socket.create_server(("127.0.0.1", 0))

    def run():
        sock, _ = server.accept()
        with sock:
            sock.recv(64)
            sock.sendall(reply)

    threading.Thread(target=run, daemon=True).start()
    monit = ConnectionMonit()
    port = server.getsockname()[1]
    monit.watching_connections = [{"host": "127.0.0.1", "port": port, "name": "w", "type": "ssh", "app": "https"}]
    check_res = monit.check_connections_state()["connections"][0]["check_res"]
    server.close()
    assert check_res["open"] and check_res["app"] is expected
