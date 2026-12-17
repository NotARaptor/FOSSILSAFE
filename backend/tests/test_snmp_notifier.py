import asyncio
import socket
import sys

from backend.notifications.snmp_notifier import SnmpNotifier


def test_snmp_notifier_dispatches_v2c_trap_over_udp():
    """Verify SnmpNotifier sends a real SNMPv2c trap datagram using pysnmp 7."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("127.0.0.1", 0))
        sock.settimeout(2.0)
        port = sock.getsockname()[1]

        notifier = SnmpNotifier({
            "enabled": True,
            "target_ip": "127.0.0.1",
            "target_port": port,
            "community": "public",
        })
        ok, err = notifier.send("job_completed", {"job_id": 42, "status": "completed"})
        assert ok is True
        assert err is None

        packet, _addr = sock.recvfrom(4096)
        assert b"public" in packet
        assert b"42" in packet
    finally:
        sock.close()


def test_snmp_notifier_works_inside_running_event_loop():
    """Verify SnmpNotifier remains callable from threads running an asyncio event loop."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("127.0.0.1", 0))
        sock.settimeout(2.0)
        port = sock.getsockname()[1]

        notifier = SnmpNotifier({
            "enabled": True,
            "target_ip": "127.0.0.1",
            "target_port": port,
            "community": "public",
        })

        async def _invoke():
            return notifier.test_connection()

        ok, msg = asyncio.run(_invoke())
        assert ok is True
        assert "Test trap sent successfully" in msg
    finally:
        sock.close()


def test_snmp_notifier_handles_missing_library_gracefully(monkeypatch):
    """Verify SnmpNotifier returns an informative error if pysnmp cannot be imported."""
    monkeypatch.setitem(sys.modules, "pysnmp", None)
    monkeypatch.setitem(sys.modules, "pysnmp.hlapi", None)
    monkeypatch.setitem(sys.modules, "pysnmp.hlapi.v3arch", None)
    monkeypatch.setitem(sys.modules, "pysnmp.hlapi.v3arch.asyncio", None)
    notifier = SnmpNotifier({"enabled": True, "target_ip": "127.0.0.1"})
    ok, err = notifier.send("default", {"job_id": 1})
    assert ok is False
    assert err is not None and "SNMP" in err
