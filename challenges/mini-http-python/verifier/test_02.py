"""Stage 2 black-box tests: read a request head and send a valid 200 response."""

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


class HttpConn:
    def __init__(self, port, timeout=None):
        self.timeout = TIMEOUT if timeout is None else timeout
        self.sock = connect(port, self.timeout)
        self.buf = b""

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def send(self, data):
        self.sock.sendall(data)

    def _fill(self):
        chunk = self.sock.recv(65536)
        if not chunk:
            raise EOFError("server closed connection; buffered=%r" % self.buf[:200])
        self.buf += chunk

    def read_response(self):
        while b"\r\n\r\n" not in self.buf:
            self._fill()
        raw_head, self.buf = self.buf.split(b"\r\n\r\n", 1)
        lines = raw_head.decode("iso-8859-1").split("\r\n")
        status = lines[0]
        headers = {}
        for line in lines[1:]:
            if ":" not in line:
                raise AssertionError("malformed response header line: %r" % line)
            name, value = line.split(":", 1)
            headers[name.strip().lower()] = value.strip()
        if "content-length" not in headers:
            raise AssertionError("response has no Content-Length header: %r" % raw_head)
        try:
            length = int(headers["content-length"])
        except ValueError:
            raise AssertionError("invalid Content-Length: %r" % headers["content-length"])
        while len(self.buf) < length:
            self._fill()
        body, self.buf = self.buf[:length], self.buf[length:]
        return status, headers, body

    def expect_eof(self):
        if self.buf:
            raise AssertionError("unexpected extra bytes after response: %r" % self.buf[:200])
        old = self.sock.gettimeout()
        self.sock.settimeout(min(self.timeout, 3.0))
        try:
            data = self.sock.recv(1)
        except socket.timeout:
            raise AssertionError("server kept the connection open; expected EOF after response")
        finally:
            self.sock.settimeout(old)
        if data != b"":
            raise AssertionError("unexpected bytes after response: %r" % data)


def build_request(method, target, headers=(), body=b"", version="HTTP/1.1"):
    head = ("%s %s %s\r\n" % (method, target, version)).encode("iso-8859-1")
    for name, value in headers:
        head += ("%s: %s\r\n" % (name, value)).encode("iso-8859-1")
    return head + b"\r\n" + body


REQUEST_GET_ROOT = build_request(
    "GET", "/", [("Host", "localhost"), ("Connection", "close")]
)


class Stage02Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = Server()
        cls.server.wait_ready()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()

    def exchange(self, raw):
        conn = HttpConn(self.server.port)
        self.addCleanup(conn.close)
        conn.send(raw)
        status, headers, body = conn.read_response()
        conn.expect_eof()
        return status, headers, body

    def test_get_root_returns_exact_hello_world_response(self):
        status, headers, body = self.exchange(REQUEST_GET_ROOT)
        self.assertEqual(status, "HTTP/1.1 200 OK")
        self.assertEqual(headers.get("content-length"), "13")
        self.assertEqual(body, b"Hello, world!")
        self.assertTrue(
            headers.get("content-type", "").lower().startswith("text/plain"),
            "Content-Type should be text/plain; got %r" % headers.get("content-type"),
        )
        self.assertEqual(headers.get("connection", "").lower(), "close")

    def test_serves_multiple_sequential_connections(self):
        for attempt in range(3):
            with self.subTest(attempt=attempt):
                status, headers, body = self.exchange(REQUEST_GET_ROOT)
                self.assertEqual(status, "HTTP/1.1 200 OK")
                self.assertEqual(body, b"Hello, world!")
                self.assertEqual(headers.get("content-length"), "13")

    def test_request_with_fragmented_head_still_gets_response(self):
        conn = HttpConn(self.server.port)
        self.addCleanup(conn.close)
        for chunk in (b"GET / HT", b"TP/1.1\r\nHo", b"st: localhost\r\nConnection: close\r\n", b"\r\n"):
            conn.send(chunk)
            time.sleep(0.02)
        status, headers, body = conn.read_response()
        self.assertEqual(status, "HTTP/1.1 200 OK")
        self.assertEqual(body, b"Hello, world!")
        self.assertEqual(headers.get("content-length"), "13")
        conn.expect_eof()


if __name__ == "__main__":
    unittest.main(verbosity=2)
