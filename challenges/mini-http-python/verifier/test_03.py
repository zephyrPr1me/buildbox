"""Stage 3 black-box tests: routing for /, /echo/<segment>, 404, and 405."""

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


def request_bytes(method="GET", target="/", *, headers=(), body=b"", version="HTTP/1.1"):
    hdrs = [("Host", "localhost"), ("Connection", "close"), *headers]
    return build_request(method, target, hdrs, body, version)


class Stage03Tests(unittest.TestCase):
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
        self.assertEqual(
            headers.get("connection", "").lower(),
            "close",
            "Stage 3 responses must close the connection (headers=%r)" % headers,
        )
        self.assertEqual(
            headers.get("content-length"),
            str(len(body)),
            "Content-Length must equal actual body length",
        )
        conn.expect_eof()
        return status, headers, body

    def test_get_root_returns_hello_world(self):
        for target in ("/", "/?cache=1", "/?x=1&y=2"):
            with self.subTest(target=target):
                status, headers, body = self.exchange(request_bytes("GET", target))
                self.assertEqual(status, "HTTP/1.1 200 OK")
                self.assertEqual(body, b"Hello, world!")
                self.assertEqual(headers.get("content-length"), "13")

    def test_get_echo_segment_returns_segment(self):
        cases = {
            "/echo/buildbox": b"buildbox",
            "/echo/a-b_c": b"a-b_c",
            "/echo/hello?x=1": b"hello",
            "/echo/Hello%20World": b"Hello%20World",
            "/echo/123?": b"123",
        }
        for target, expected in cases.items():
            with self.subTest(target=target):
                status, headers, body = self.exchange(request_bytes("GET", target))
                self.assertEqual(status, "HTTP/1.1 200 OK")
                self.assertEqual(body, expected)
                self.assertEqual(headers.get("content-length"), str(len(expected)))

    def test_unknown_paths_return_404_not_found(self):
        for target in ("/missing", "/nope?x=1", "/echo/", "/echo/a/b", "/index.html", "/echo//x"):
            with self.subTest(target=target):
                status, headers, body = self.exchange(request_bytes("GET", target))
                self.assertEqual(status, "HTTP/1.1 404 Not Found")
                self.assertEqual(body, b"Not Found")
                self.assertEqual(headers.get("content-length"), "9")

    def test_unsupported_methods_return_405_with_allow(self):
        cases = [
            ("PUT", "/", "GET"),
            ("DELETE", "/", "GET"),
            ("HEAD", "/", "GET"),
            ("GET", "/echo", "POST"),
            ("POST", "/", "GET"),
            ("DELETE", "/echo/abc", "GET"),
            ("POST", "/echo/abc", "GET"),
        ]
        for method, target, allow in cases:
            with self.subTest(method=method, target=target):
                raw = request_bytes(method, target, headers=[("Content-Length", "0")])
                status, headers, body = self.exchange(raw)
                self.assertEqual(status, "HTTP/1.1 405 Method Not Allowed")
                self.assertEqual(body, b"Method Not Allowed")
                self.assertEqual(headers.get("content-length"), "18")
                self.assertEqual(headers.get("allow"), allow)

    def test_root_with_query_string_does_not_affect_routing(self):
        status, headers, body = self.exchange(request_bytes("GET", "/?a=/echo/x"))
        self.assertEqual(status, "HTTP/1.1 200 OK")
        self.assertEqual(body, b"Hello, world!")


if __name__ == "__main__":
    unittest.main(verbosity=2)
