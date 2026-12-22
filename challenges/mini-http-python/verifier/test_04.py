"""Stage 4 black-box tests: Content-Length, POST /echo, 400 and 413 errors."""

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


def post_echo(body, *, content_length=None, header_name="Content-Length"):
    length = len(body) if content_length is None else content_length
    headers = [
        ("Host", "localhost"),
        ("Connection", "close"),
        (header_name, str(length)),
    ]
    return build_request("POST", "/echo", headers, body)


class Stage04Tests(unittest.TestCase):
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
            "Responses in this test must close the connection (headers=%r)" % headers,
        )
        self.assertEqual(headers.get("content-length"), str(len(body)))
        conn.expect_eof()
        return status, headers, body

    def test_post_echo_returns_binary_body_verbatim(self):
        bodies = [
            b"hello world",
            b"a\r\n\r\nb\x00\xff\n\x01",
            b"\r\n\r\n",
            b"\x00" * 64,
            bytes(range(256)),
        ]
        for body in bodies:
            with self.subTest(body=body[:20]):
                status, headers, echoed = self.exchange(post_echo(body))
                self.assertEqual(status, "HTTP/1.1 200 OK")
                self.assertEqual(echoed, body)
                self.assertEqual(headers.get("content-length"), str(len(body)))
                self.assertTrue(
                    headers.get("content-type", "").lower().startswith("application/octet-stream"),
                    "echo Content-Type should be application/octet-stream; got %r"
                    % headers.get("content-type"),
                )

    def test_post_echo_empty_and_missing_content_length(self):
        with self.subTest("Content-Length: 0"):
            status, headers, body = self.exchange(post_echo(b"", content_length=0))
            self.assertEqual(status, "HTTP/1.1 200 OK")
            self.assertEqual(body, b"")
            self.assertEqual(headers.get("content-length"), "0")
        with self.subTest("missing Content-Length"):
            raw = build_request(
                "POST", "/echo", [("Host", "localhost"), ("Connection", "close")]
            )
            status, headers, body = self.exchange(raw)
            self.assertEqual(status, "HTTP/1.1 200 OK")
            self.assertEqual(body, b"")
            self.assertEqual(headers.get("content-length"), "0")

    def test_lowercase_content_length_and_fragmented_head_and_body(self):
        body = b"fragmented-body-\x00-with-\r\n\r\n-markers"
        raw = post_echo(body, header_name="content-length")
        head, _, body_part = raw.partition(b"\r\n\r\n")
        conn = HttpConn(self.server.port)
        self.addCleanup(conn.close)

        # Send the head in three pieces and the body in three pieces.
        cut1 = len(head) // 3
        cut2 = (2 * len(head)) // 3
        for chunk in (head[:cut1], head[cut1:cut2], head[cut2:]):
            conn.send(chunk)
            time.sleep(0.02)
        conn.send(b"\r\n\r\n")
        time.sleep(0.02)
        third = len(body_part) // 3
        for chunk in (body_part[:third], body_part[third:2 * third], body_part[2 * third:]):
            if chunk:
                conn.send(chunk)
                time.sleep(0.02)

        status, headers, echoed = conn.read_response()
        self.assertEqual(status, "HTTP/1.1 200 OK")
        self.assertEqual(echoed, body)
        self.assertEqual(headers.get("connection", "").lower(), "close")
        conn.expect_eof()

    def test_invalid_content_length_returns_400_bad_request(self):
        for value in ("abc", "-5", "+5", "12 34", "", "1.5", "0x10"):
            with self.subTest(value=value):
                raw = (
                    b"POST /echo HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n"
                    + ("Content-Length: %s\r\n" % value).encode("iso-8859-1")
                    + b"\r\n"
                )
                status, headers, body = self.exchange(raw)
                self.assertEqual(status, "HTTP/1.1 400 Bad Request")
                self.assertEqual(body, b"Bad Request")
                self.assertEqual(headers.get("content-length"), "11")

    def test_oversized_declared_body_returns_413_without_waiting_for_body(self):
        for declared in (1048577, 5000000):
            with self.subTest(declared=declared):
                raw = build_request(
                    "POST",
                    "/echo",
                    [
                        ("Host", "localhost"),
                        ("Connection", "close"),
                        ("Content-Length", str(declared)),
                    ],
                )
                start = time.monotonic()
                status, headers, body = self.exchange(raw)
                elapsed = time.monotonic() - start
                self.assertEqual(status, "HTTP/1.1 413 Payload Too Large")
                self.assertEqual(body, b"Payload Too Large")
                self.assertEqual(headers.get("content-length"), "17")
                self.assertLess(
                    elapsed,
                    min(TIMEOUT, 4.0),
                    "413 must be sent immediately after reading the headers",
                )

    def test_echo_route_method_precedence(self):
        raw = build_request(
            "POST",
            "/echo/sub",
            [("Host", "localhost"), ("Connection", "close"), ("Content-Length", "0")],
        )
        status, headers, body = self.exchange(raw)
        self.assertEqual(status, "HTTP/1.1 405 Method Not Allowed")
        self.assertEqual(body, b"Method Not Allowed")
        self.assertEqual(headers.get("allow"), "GET")

        raw = build_request(
            "GET", "/echo", [("Host", "localhost"), ("Connection", "close")]
        )
        status, headers, body = self.exchange(raw)
        self.assertEqual(status, "HTTP/1.1 405 Method Not Allowed")
        self.assertEqual(body, b"Method Not Allowed")
        self.assertEqual(headers.get("allow"), "POST")


if __name__ == "__main__":
    unittest.main(verbosity=2)
