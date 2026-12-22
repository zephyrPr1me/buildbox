#!/usr/bin/env python3
"""BuildBox starter — Build Your Own HTTP/1.1 Server.

Implement the stages in challenges/mini-http-python/stages/.
This starter only parses CLI flags; every stage feature is a TODO.
"""

from __future__ import annotations

import argparse
import sys


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Minimal HTTP/1.1 server on 127.0.0.1")
    parser.add_argument(
        "--port",
        type=int,
        required=True,
        help="TCP port to listen on (always bind 127.0.0.1)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    # TODO(stage 01): create a TCP socket, bind 127.0.0.1:<port>, listen(), and
    #                 accept connections in a loop until the process is killed.
    # TODO(stage 02): read a request head up to CRLFCRLF and write the
    #                 "HTTP/1.1 200 OK" response with body "Hello, world!".
    # TODO(stage 03): route GET /, GET /echo/<segment>, 404, and 405 (+ Allow).
    # TODO(stage 04): parse Content-Length, read the body, echo POST /echo,
    #                 and reject invalid/oversized bodies with 400/413.
    # TODO(stage 05): support persistent HTTP/1.1 connections and Connection:
    #                 close / HTTP/1.0 connection semantics.
    # TODO(stage 06): handle concurrent clients, malformed request lines (400),
    #                 and request heads over 8192 bytes (431).

    print(
        f"TODO: implement stage 01 — bind TCP 127.0.0.1:{args.port} and accept connections",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
