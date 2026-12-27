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


def conn_long_lines(conn, optional=False, flapping=False):
    """The short line and what is known about the service, e.g., its version"""
    check_res = conn["check_res"]
    health = conn_health(conn)
    app = defvalkey(check_res, "app")
    if health == DOWN:
        attempts = defvalkey(check_res, "attempts", 0)
        info = f"no connection after {attempts} attempts" if attempts else "no connection"
        if defvalkey(check_res, "local_listen") is False:
            info += ", nothing listens on the port: the SSH tunnel is not connected"
    elif health == NO_ANSWER:
        info = "the port is open, but the target behind the tunnel is silent or down"
    else:
        info = app if isinstance(app, str) else f'{conn["app"]} answers' if app else "the port is open"
    error = defvalkey(check_res, "test_status")
    if error:
        info += f", error: {error}"
    return f"{conn_line(conn, optional, flapping)}\n    {info}"


def change_line(conn, old_health=None, old_app=None):
    """One line about a connection that has just changed"""
    health, app = conn_health(conn), defvalkey(conn["check_res"], "app")
    if health == OK and old_health == OK and old_app and old_app != app:
        return f'ℹ️ {conn["name"]} has a new version: {app}, before: {old_app}'
    verdict = {OK: "is up", NO_ANSWER: "does not answer, the tunnel is up", DOWN: "is DOWN"}[health]
    return f'{conn_icon(conn)} {conn["name"]} {verdict}'


def summary_line(conns):
    bad = [conn for conn in conns if conn_health(conn) != OK]
    if not bad:
        return f"✅ All {len(conns)} connections OK" if len(conns) != 1 else "✅ Connection OK"
    worst = DOWN if any(conn_health(conn) == DOWN for conn in bad) else NO_ANSWER
    names = ", ".join(conn["name"] for conn in bad)
    return f"{ICONS[worst]} {len(bad)} of {len(conns)} connections with a problem: {names}"


def full_report(conns, optional, is_flapping, headlines=None, detailed=False):
    line = conn_long_lines if detailed else conn_line
    parts = ["\n".join(headlines or [summary_line(conns)])]
    parts.append("\n".join(line(conn, flapping=is_flapping(conn)) for conn in conns))
    if optional:
        parts.append("\n".join(["Optional:"] + [line(conn, optional=True) for conn in optional]))
    return "\n\n".join(parts)
