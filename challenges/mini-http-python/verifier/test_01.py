"""Stage 1 black-box tests: bind a TCP port and accept connections."""

import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import unittest

RUN_ARGV = json.loads(os.environ["BUILDBOX_RUN_ARGV"])
TIMEOUT = float(os.environ.get("BUILDBOX_TIMEOUT", "10"))


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def connect(port, timeout):
    sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    sock.settimeout(timeout)
    return sock


class Server:
    def __init__(self):
        self.cwd = tempfile.mkdtemp(prefix="buildbox-case-")
        self.port = free_port()
        self.proc = subprocess.Popen(
            [*RUN_ARGV, "--port", str(self.port)],
            cwd=self.cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )

    def wait_ready(self, timeout=None):
        timeout = TIMEOUT if timeout is None else timeout
        deadline = time.monotonic() + timeout
        last_error = None
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                out, err = self.proc.communicate(timeout=1)
                raise AssertionError(
                    "Server exited early with code %s before accepting connections.\n"
                    "stdout: %s\nstderr: %s"
                    % (
                        self.proc.returncode,
                        out.decode(errors="replace").strip(),
                        err.decode(errors="replace").strip(),
                    )
                )
            try:
                with connect(self.port, min(0.25, timeout)):
                    return
            except OSError as exc:
                last_error = exc
                time.sleep(0.05)
        self.stop()
        raise AssertionError(
            "Server did not accept TCP connections on 127.0.0.1:%d within %ss "
            "(last error: %s)" % (self.port, timeout, last_error)
        )

    def stop(self):
        if self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(timeout=2)
            except Exception:
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except Exception:
                    pass
        try:
            self.proc.communicate(timeout=1)
        except Exception:
            pass
        shutil.rmtree(self.cwd, ignore_errors=True)


class Stage01Tests(unittest.TestCase):
    def start_server(self):
        server = Server()
        self.addCleanup(server.stop)
        server.wait_ready()
        return server

    def test_binds_port_and_accepts_tcp_connection(self):
        server = self.start_server()
        self.assertIsNone(
            server.proc.poll(),
            "Server process must stay alive after starting; exited with %r"
            % (server.proc.poll(),),
        )
        sock = connect(server.port, TIMEOUT)
        self.addCleanup(sock.close)
        time.sleep(0.2)
        self.assertIsNone(
            server.proc.poll(),
            "Server exited after a client connection (code %r). stderr: %s"
            % (server.proc.poll(), self._stderr(server)),
        )

    def test_survives_client_that_connects_and_closes_immediately(self):
        server = self.start_server()
        for _ in range(3):
            sock = connect(server.port, TIMEOUT)
            sock.close()
        time.sleep(0.2)
        self.assertIsNone(
            server.proc.poll(),
            "Server exited after clients disconnected (code %r). stderr: %s"
            % (server.proc.poll(), self._stderr(server)),
        )
        sock = connect(server.port, TIMEOUT)
        self.addCleanup(sock.close)
        time.sleep(0.1)
        self.assertIsNone(
            server.proc.poll(),
            "Server stopped accepting connections after disconnects (code %r). stderr: %s"
            % (server.proc.poll(), self._stderr(server)),
        )

    def _stderr(self, server):
        if server.proc.poll() is not None:
            out, err = server.proc.communicate(timeout=1)
            return err.decode(errors="replace").strip()
        return "(process still running)"


if __name__ == "__main__":
    unittest.main(verbosity=2)
