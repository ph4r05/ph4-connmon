import os
import socket
import struct


def is_openvpn_answering(host, port, timeout=5.0, grace=1.0) -> bool:
    """Checks that an OpenVPN server (TCP) is behind the port. No login, keys are not needed.

    A successful connect is not enough: ssh -R accepts connections on the remote side even if the target is down, it
    closes them a moment later. So: wait a moment, then send the first packet of a handshake. The server either answers,
    or, if it uses tls-auth or tls-crypt, closes the connection, as the packet is not signed. No reaction = dead link.
    """
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(grace)
            try:
                sock.recv(1)
                return False  # closed (nothing behind the tunnel), or a different service that speaks first
            except socket.timeout:
                pass

            # P_CONTROL_HARD_RESET_CLIENT_V2, session ID, no ACKs, packet ID 0
            packet = b"\x38" + os.urandom(8) + b"\x00" + b"\x00" * 4
            sock.sendall(struct.pack(">H", len(packet)) + packet)
            sock.settimeout(timeout)
            try:
                data = sock.recv(64)
            except ConnectionResetError:
                return True
            # P_CONTROL_HARD_RESET_SERVER_V2
            return not data or (len(data) > 2 and data[2] >> 3 == 8)
    except OSError:
        return False
