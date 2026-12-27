"""Messages for people. The icon and the verdict go first, so that a phone notification shows what is wrong."""

from ph4monitlib import defvalkey

OK, NO_ANSWER, DOWN = "ok", "no answer", "down"
ICONS = {OK: "✅", NO_ANSWER: "⚠️", DOWN: "❌"}
ICON_OPTIONAL_DOWN = "⚪"
ICON_FLAPPING = "🔁"


def conn_health(conn):
    check_res = conn["check_res"]
    if not defvalkey(check_res, "open", False):
        return DOWN
    # ssh -R accepts connections even if the target is down, then the port is open, but the service does not answer
    if conn["app"] in ("ssh", "http", "https", "openvpn") and not defvalkey(check_res, "app"):
        return NO_ANSWER
    return OK


def conn_icon(conn, optional=False):
    health = conn_health(conn)
    return ICON_OPTIONAL_DOWN if optional and health != OK else ICONS[health]


def conn_line(conn, optional=False, flapping=False):
    check_res = conn["check_res"]
    health = conn_health(conn)
    local = conn["host"] in ("127.0.0.1", "localhost", "::1", "")
    address = f'{"" if local else conn["host"]}:{conn["port"]}'
    detail = {
        OK: f'{defvalkey(check_res, "check_time", 0):.2f}s',
        NO_ANSWER: f'tunnel is up, but {conn["app"]} does not answer',
        DOWN: "not connected" if optional else "DOWN",
    }[health]
    suffix = f" {ICON_FLAPPING} flapping" if flapping else ""
    return f'{conn_icon(conn, optional)} {conn["name"]} - {detail} ({conn["app"]} {address}){suffix}'


def change_line(conn):
    """One line about a connection that has just changed"""
    verdict = {OK: "is up", NO_ANSWER: "does not answer, the tunnel is up", DOWN: "is DOWN"}[conn_health(conn)]
    return f'{conn_icon(conn)} {conn["name"]} {verdict}'


def summary_line(conns):
    bad = [conn for conn in conns if conn_health(conn) != OK]
    if not bad:
        return f"✅ All {len(conns)} connections OK" if len(conns) != 1 else "✅ Connection OK"
    worst = DOWN if any(conn_health(conn) == DOWN for conn in bad) else NO_ANSWER
    names = ", ".join(conn["name"] for conn in bad)
    return f"{ICONS[worst]} {len(bad)} of {len(conns)} connections with a problem: {names}"


def full_report(conns, optional, is_flapping, headlines=None):
    parts = ["\n".join(headlines or [summary_line(conns)])]
    parts.append("\n".join(conn_line(conn, flapping=is_flapping(conn)) for conn in conns))
    if optional:
        parts.append("\n".join(["Optional:"] + [conn_line(conn, optional=True) for conn in optional]))
    return "\n\n".join(parts)
