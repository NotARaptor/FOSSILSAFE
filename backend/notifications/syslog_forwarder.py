"""RFC 5424 remote syslog forwarder (UDP, TCP, or verified TLS)."""
from datetime import datetime, timezone
import logging
import socket
import ssl
from typing import Dict, Optional, Tuple

logger = logging.getLogger(__name__)

_SEVERITY_MAP = {
    "critical": 2,
    "error": 3,
    "warning": 4,
    "notice": 5,
    "info": 6,
    "debug": 7,
}


def format_rfc5424(
    message: str,
    severity: str = "info",
    facility: int = 16,
    hostname: str = "fossilsafe",
    app_name: str = "fossilsafe",
    msg_id: str = "-",
    timestamp: Optional[datetime] = None,
) -> str:
    """Format a message according to RFC 5424."""
    sev_num = _SEVERITY_MAP.get((severity or "info").lower(), 6)
    pri = (max(0, min(int(facility), 23)) * 8) + sev_num
    ts = (timestamp or datetime.now(timezone.utc)).astimezone(timezone.utc)
    ts_str = ts.isoformat().replace("+00:00", "Z")
    clean_msg = str(message or "").replace("\r", " ").replace("\n", " ")
    safe_host = str(hostname or "-").split()[0][:255]
    safe_app = str(app_name or "-").split()[0][:48]
    safe_msgid = str(msg_id or "-").split()[0][:32]
    return f"<{pri}>1 {ts_str} {safe_host} {safe_app} - {safe_msgid} - {clean_msg}"


class SyslogForwarder:
    """Sends RFC 5424 syslog messages over UDP, TCP, or TLS (cert-verified by default)."""

    def __init__(self, config: Dict):
        self.enabled = bool(config.get("enabled", False))
        self.host = str(config.get("host") or "").strip()
        self.port = int(config.get("port") or 514)
        self.protocol = str(config.get("protocol") or "udp").strip().lower()
        self.facility = int(config.get("facility") or 16)
        self.verify_tls = bool(config.get("verify_tls", True))
        self.timeout = float(config.get("timeout") or 5.0)
        self.hostname = str(config.get("hostname") or socket.gethostname())

    def send(self, event_type: str, data: Dict) -> Tuple[bool, Optional[str]]:
        if not self.enabled:
            return True, None
        if not self.host:
            return False, "Syslog host is not configured"
        if self.protocol not in ("udp", "tcp", "tls"):
            return False, f"Unsupported syslog protocol: {self.protocol}"

        severity = str((data or {}).get("severity") or ("error" if "fail" in event_type or "error" in event_type else "info"))
        msg = (data or {}).get("message") or event_type
        frame = format_rfc5424(
            message=f"[{event_type}] {msg}",
            severity=severity,
            facility=self.facility,
            hostname=self.hostname,
            msg_id=event_type,
        ).encode("utf-8")

        try:
            if self.protocol == "udp":
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                    sock.settimeout(self.timeout)
                    sock.sendto(frame, (self.host, self.port))
            elif self.protocol == "tcp":
                with socket.create_connection((self.host, self.port), timeout=self.timeout) as sock:
                    sock.sendall(frame + b"\n")
            else:
                ctx = ssl.create_default_context()
                if not self.verify_tls:
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE
                with socket.create_connection((self.host, self.port), timeout=self.timeout) as raw_sock:
                    with ctx.wrap_socket(raw_sock, server_hostname=self.host) as tls_sock:
                        tls_sock.sendall(frame + b"\n")
            return True, None
        except Exception as exc:
            logger.warning("Syslog send failed: %s", exc)
            return False, str(exc)

    def is_enabled(self) -> bool:
        return self.enabled

    def test_connection(self) -> Tuple[bool, str]:
        ok, err = self.send("test", {"severity": "info", "message": "FossilSafe syslog test"})
        return (True, "Syslog test sent") if ok else (False, err or "Syslog send failed")
