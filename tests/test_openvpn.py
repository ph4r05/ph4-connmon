import socket
import threading
import time

import pytest

from ph4connmon.conn import ConnectionMonit
from ph4connmon.openvpn import is_openvpn_answering


def reply(sock):
    assert sock.recv(64)[2] == 0x38
    sock.sendall(b"\x00\x0e\x40" + b"\x00" * 13)


def reject(sock):
    sock.recv(64)  # tls-auth, tls-crypt


def other_service(sock):
    sock.sendall(b"SSH-2.0-OpenSSH_9.6\r\n")
    time.sleep(0.5)


@pytest.fixture
def serve():
    servers = []

    def start(handler):
        server = socket.create_server(("127.0.0.1", 0))
        servers.append(server)

        def run():
            while True:
                try:
                    sock, _ = server.accept()
                except OSError:
                    return
                with sock:
                    handler(sock)

        threading.Thread(target=run, daemon=True).start()
        return server.getsockname()[1]

    yield start
    for server in servers:
        server.close()


@pytest.mark.parametrize(
    "handler, expected",
    [
        (reply, True),
        (reject, True),
        (lambda sock: None, False),  # ssh -R with nothing behind it
        (lambda sock: time.sleep(2), False),  # dead link
        (other_service, False),
    ],
)
def test_is_openvpn_answering(serve, handler, expected):
    assert is_openvpn_answering("127.0.0.1", serve(handler), timeout=0.5, grace=0.2) is expected


def test_closed_port():
    assert not is_openvpn_answering("127.0.0.1", 1, timeout=0.5)


def test_check_interval(serve):
    count = []
    monit = ConnectionMonit()
    port = serve(lambda sock: (count.append(1), reject(sock)))
    monit.watching_connections = [
        {"host": "127.0.0.1", "port": port, "name": "vpn", "type": "ssh", "app": "openvpn", "report": False}
    ]
    for _ in range(3):
        status = monit.check_connections_state()
        report = monit.gen_report(status, extended=True)
        assert report.startswith(f"vpn @ 127.0.0.1:{port} - openvpn over ssh, open: True (0x), app: True, ")
        assert report.endswith("s, optional")
        assert monit.gen_report(status) == ""
    assert len(count) == 1
