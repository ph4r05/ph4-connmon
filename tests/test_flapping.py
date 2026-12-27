import json
from types import SimpleNamespace

import pytest

from ph4connmon import conn as conn_module
from ph4connmon.conn import ConnectionMonit


@pytest.fixture
def monit(monkeypatch):
    monit = ConnectionMonit()
    monit.args = SimpleNamespace(json_log=None)
    monit.clock = 1_000_000.0
    monit.sent, monit.emails = [], []
    monkeypatch.setattr(conn_module.time, "time", lambda: monit.clock)
    monkeypatch.setattr(monit, "send_telegram_notif_on_main", monit.sent.append)
    monkeypatch.setattr(monit, "notify_via_email_async", lambda msg, subject: monit.emails.append(msg))
    return monit


def check(monit, after=60, **is_open):
    monit.clock += after
    monit.on_new_conn_state(
        {
            "connections": [
                {
                    "name": n,
                    "host": "h",
                    "port": 1,
                    "type": "ssh",
                    "app": "ssh",
                    "check_res": {"open": x, "app": x},
                }
                for n, x in is_open.items()
            ]
        }
    )


def test_flapping_tunnel_is_silenced_but_others_are_reported(monit):
    for i in range(7):
        check(monit, a=i % 2 == 0, b=True)
    assert len(monit.sent) == 7
    assert monit.sent[-1].startswith("🔁 a is FLAPPING, 6 changes")

    for i in range(20):
        check(monit, a=i % 2 == 1, b=True)
    assert len(monit.sent) == 7

    check(monit, a=True, b=False)  # real failure of the other tunnel
    assert len(monit.sent) == 8
    assert monit.sent[-1].splitlines() == [
        "❌ b is DOWN",
        "",
        "✅ a - 0.00s (ssh h:1) 🔁 flapping",
        "❌ b - DOWN (ssh h:1)",
    ]

    check(monit, a=False, b=False)
    check(monit, after=900, a=False, b=False)
    assert len(monit.sent) == 9
    assert monit.sent[-1].startswith("❌ a is DOWN, STABLE AGAIN after 27 changes")
    assert len(monit.event_log_deque) == 30  # silenced changes too
    assert len(monit.emails) == len(monit.sent)
    assert all(email.startswith(msg + "\n\n--- Details ---") for email, msg in zip(monit.emails, monit.sent))


def test_connection_without_report_is_only_shown(monit):
    def check_both(a, vpn):
        monit.clock += 60
        base = {"host": "h", "port": 1, "type": "ssh", "app": "ssh"}
        monit.on_new_conn_state(
            {
                "connections": [
                    {**base, "name": "a", "check_res": {"open": a, "app": a}},
                    {**base, "name": "vpn", "report": False, "check_res": {"open": vpn, "app": vpn}},
                ]
            }
        )

    check_both(a=True, vpn=True)
    check_both(a=True, vpn=False)
    assert len(monit.sent) == 1
    assert monit.sent[0].splitlines() == [
        "✅ Connection OK",
        "",
        "✅ a - 0.00s (ssh h:1)",
        "",
        "Optional:",
        "✅ vpn - 0.00s (ssh h:1)",
    ]

    for i in range(20):  # flapping of an optional connection is silent
        check_both(a=True, vpn=i % 2 == 0)
    assert len(monit.sent) == 1

    check_both(a=False, vpn=False)
    assert len(monit.sent) == 2
    assert monit.sent[1].startswith("❌ a is DOWN\n")
    assert monit.sent[1].endswith("⚪ vpn - not connected (ssh h:1)")


def test_mute_does_not_stop_emails(monit):
    monit.mute_telegram.mute("10m")
    check(monit, a=True)
    assert monit.sent == []
    assert len(monit.emails) == 1


def test_config(tmp_path):
    monit = ConnectionMonit()
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"flap_settle_minutes": 5}))
    monit.args = SimpleNamespace(config=str(path))
    monit.load_config()
    assert monit.flap_filter.settle == 300
    assert monit.flap_filter.max_changes == 5
