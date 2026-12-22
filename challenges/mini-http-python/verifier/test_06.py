"""Stage 6 black-box tests: concurrency, malformed requests, and size limits."""

import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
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


class Stage06Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = Server()
        cls.server.wait_ready()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()

    def exchange(self, raw, *, timeout=None):
        conn = HttpConn(self.server.port, timeout)
        self.addCleanup(conn.close)
        conn.send(raw)
        status, headers, body = conn.read_response()
        self.assertEqual(
            headers.get("content-length"),
            str(len(body)),
            "Content-Length must equal actual body length",
        )
        conn.expect_eof()
        return status, headers, body

    def assert_valid_root(self, *, timeout=None):
        status, headers, body = self.exchange(
            request_bytes("GET", "/"), timeout=timeout
        )
        self.assertEqual(status, "HTTP/1.1 200 OK")
        self.assertEqual(body, b"Hello, world!")

    def test_slow_clients_do_not_block_concurrent_requests(self):
        port = self.server.port
        slow = [connect(port, TIMEOUT) for _ in range(4)]
        for sock in slow:
            self.addCleanup(sock.close)
        slow[0].sendall(b"GET / HT")  # partial request head, then silence
        slow[1].close()  # abrupt disconnect

        n = 12
        barrier = threading.Barrier(n)
        errors = []
        successes = []
        lock = threading.Lock()

        def worker(index):
            try:
                barrier.wait(timeout=3)
                conn = HttpConn(port, timeout=min(TIMEOUT, 4.0))
                try:
                    conn.send(
                        build_request(
                            "GET", "/", [("Host", "localhost"), ("Connection", "close")]
                        )
                    )
                    status, headers, body = conn.read_response()
                    if status != "HTTP/1.1 200 OK" or body != b"Hello, world!":
                        raise AssertionError("got %r with body %r" % (status, body))
                    conn.expect_eof()
                    with lock:
                        successes.append(index)
                finally:
                    conn.close()
            except Exception as exc:
                with lock:
                    errors.append("client %d: %s: %s" % (index, type(exc).__name__, exc))

        threads = [
            threading.Thread(target=worker, args=(i,), daemon=True) for i in range(n)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=8.0)

        self.assertFalse(
            any(thread.is_alive() for thread in threads),
            "Concurrent client threads did not finish within 8s (server likely blocked)",
        )
        self.assertEqual(
            errors,
            [],
            "Concurrent clients failed while slow clients were connected: %s" % errors[:5],
        )
        self.assertEqual(len(successes), n)

        # The slow client that sent a partial head must still be served when it finishes.
        slow[0].settimeout(min(TIMEOUT, 4.0))
        slow[0].sendall(b"TP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
        data = b""
        try:
            while True:
                chunk = slow[0].recv(4096)
                if not chunk:
                    break
                data += chunk
        except socket.timeout:
            self.fail("Slow client received no response after completing its request")
        self.assertTrue(
            data.startswith(b"HTTP/1.1 200 OK"),
            "Slow client response was not 200 OK: %r" % data[:200],
        )
        self.assertTrue(
            data.endswith(b"Hello, world!"),
            "Slow client response body was wrong: %r" % data[-40:],
        )
        self.assert_valid_root()

    def test_malformed_request_lines_return_400_and_server_survives(self):
        malformed = [
            b"GARBAGE\r\n\r\n",
            b"GET /\r\n\r\n",
            b"GET / HTTP/1.1 \r\nHost: localhost\r\nConnection: close\r\n\r\n",
            b" GET / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n",
            b"GET  / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n",
            b"get / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n",
            b"GET / HTTP/2.0\r\nHost: localhost\r\nConnection: close\r\n\r\n",
            b"GET / HTTP/1.1 extra\r\nHost: localhost\r\nConnection: close\r\n\r\n",
        ]
        for raw in malformed:
            with self.subTest(raw=raw[:40]):
                status, headers, body = self.exchange(raw)
                self.assertEqual(status, "HTTP/1.1 400 Bad Request")
                self.assertEqual(body, b"Bad Request")
                self.assertEqual(headers.get("content-length"), "11")
                self.assertEqual(headers.get("connection", "").lower(), "close")
        self.assert_valid_root()

    def test_oversized_head_without_terminator_returns_431(self):
        prefix = b"GET / HTTP/1.1\r\nX-Pad: "
        payload = prefix + b"A" * (8192 - len(prefix))
        self.assertEqual(len(payload), 8192)
        self.assertNotIn(b"\r\n\r\n", payload)

        status, headers, body = self.exchange(payload, timeout=min(TIMEOUT, 5.0))
        self.assertEqual(status, "HTTP/1.1 431 Request Header Fields Too Large")
        self.assertEqual(body, b"Request Header Fields Too Large")
        self.assertEqual(headers.get("content-length"), "31")
        self.assertEqual(headers.get("connection", "").lower(), "close")
        self.assert_valid_root()

    def test_head_at_exactly_8192_bytes_is_accepted(self):
        prefix = b"GET / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\nX-Pad: "
        suffix = b"\r\n\r\n"
        pad_length = 8192 - len(prefix) - len(suffix)
        self.assertGreater(pad_length, 0)
        raw = prefix + b"A" * pad_length + suffix
        self.assertEqual(len(raw), 8192)
        self.assertEqual(raw.find(b"\r\n\r\n") + 4, 8192)

        status, headers, body = self.exchange(raw)
        self.assertEqual(status, "HTTP/1.1 200 OK")
        self.assertEqual(body, b"Hello, world!")

    def test_abrupt_client_disconnects_do_not_crash_server(self):
        port = self.server.port
        sock = connect(port, TIMEOUT)
        sock.close()

        sock = connect(port, TIMEOUT)
        sock.sendall(b"GET / HT")
        sock.close()

        sock = connect(port, TIMEOUT)
        sock.sendall(
            b"POST /echo HTTP/1.1\r\nHost: localhost\r\nContent-Length: 100\r\n\r\nhello"
        )
        sock.close()

        time.sleep(0.2)
        self.assertIsNone(
            self.server.proc.poll(),
            "Server exited after abrupt client disconnects (code %r)"
            % (self.server.proc.poll(),),
        )
        self.assert_valid_root()


if __name__ == "__main__":
    unittest.main(verbosity=2)
