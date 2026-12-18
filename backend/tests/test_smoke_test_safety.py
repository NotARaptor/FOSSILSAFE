import json
import os
import stat
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def _write_exec(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def test_smoke_test_offline_changer_never_triggers_recovery_or_media_ops(tmp_path):
    """Offline changer smoke check warns clearly and issues zero POST/recovery/media calls."""
    recorded_requests = []

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            recorded_requests.append(("GET", self.path))
            if self.path == "/api/healthz":
                payload = json.dumps({"status": "healthy", "success": True}).encode()
                self.send_response(200)
            elif self.path == "/api/status":
                payload = json.dumps({
                    "library_online": False,
                    "library_info": {"error": "changer unit attention / offline"},
                }).encode()
                self.send_response(200)
            else:
                payload = b"{}"
                self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self):
            recorded_requests.append(("POST", self.path))
            self.send_response(500)
            self.end_headers()

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        stub_bin = tmp_path / "bin"
        stub_bin.mkdir()
        for tool in ("mkltfs", "ltfs", "mtx", "fusermount3", "sg_turs", "fuser"):
            _write_exec(stub_bin / tool, "#!/usr/bin/env bash\nexit 0\n")

        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps({"changer_path": "/dev/sg9"}), encoding="utf-8")

        repo_root = Path(__file__).resolve().parents[2]
        smoke_script = repo_root / "scripts" / "smoke_test.sh"

        env = os.environ.copy()
        env["PATH"] = f"{stub_bin}:{env.get('PATH', '')}"
        env["FOSSILSAFE_CONFIG_PATH"] = str(cfg_path)
        env["BACKEND_PORT"] = str(port)
        env["HEADLESS"] = "1"
        env["PYTHON_BIN"] = sys.executable

        # Use real curl when loopback TCP is permitted; fall back to offline request-recording shim in network-restricted sandboxes
        req_log = tmp_path / "shim_requests.jsonl"
        probe = subprocess.run(["curl", "-fsS", "--max-time", "2", f"http://127.0.0.1:{port}/api/healthz"], capture_output=True)
        recorded_requests.clear()
        if probe.returncode != 0:
            curl_shim = stub_bin / "curl"
            _write_exec(
                curl_shim,
                f"""#!{sys.executable}
import json, sys
args = sys.argv[1:]
out_file, write_fmt, url, method = None, None, None, "GET"
i = 0
while i < len(args):
    a = args[i]
    if a == "-o" and i + 1 < len(args): out_file = args[i + 1]; i += 2
    elif a == "-w" and i + 1 < len(args): write_fmt = args[i + 1]; i += 2
    elif a in ("--max-time", "-H"): i += 2
    elif a in ("-d", "--data"): method = "POST"; i += 2
    elif a == "-X" and i + 1 < len(args): method = args[i + 1]; i += 2
    elif a.startswith("-"): i += 1
    else: url = a; i += 1
path = "/" + "/".join((url or "").split("/")[3:]) if url else "/"
open({str(req_log)!r}, "a").write(json.dumps([method, path]) + "\\n")
if path == "/api/healthz":
    code, body = "200", json.dumps({{"status": "healthy", "success": True}}).encode()
elif path == "/api/status":
    code, body = "200", json.dumps({{"library_online": False, "library_info": {{"error": "changer unit attention / offline"}}}}).encode()
else:
    code, body = "404", b"{{}}"
if out_file:
    open(out_file, "wb").write(body)
elif body:
    sys.stdout.buffer.write(body)
if write_fmt:
    sys.stdout.write(code)
""",
            )
            env["CURL_BIN"] = str(curl_shim)

        proc = subprocess.run(
            ["bash", str(smoke_script)],
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
        )
        if req_log.exists():
            recorded_requests.extend(tuple(json.loads(line)) for line in req_log.read_text().splitlines() if line.strip())
        assert proc.returncode == 0, f"smoke_test failed ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        assert "degraded/offline" in proc.stderr
        assert "Next action:" in proc.stderr
        assert "force_unload" not in proc.stderr

        # Verify strictly read-only HTTP calls occurred
        post_calls = [req for req in recorded_requests if req[0] != "GET"]
        assert post_calls == [], f"Unexpected mutating requests during smoke check: {post_calls}"
        assert not any("recover" in p or "unload" in p or "load" in p or "clean" in p for _, p in recorded_requests)
    finally:
        server.shutdown()
        server.server_close()
