#!/usr/bin/env python3
"""Provider requests end by a total deadline and refuse a body over the byte cap."""
import errno
import time
import socket
import ssl
import threading
import traceback
import urllib.error
from contextlib import contextmanager, nullcontext, suppress
from pathlib import Path
from unittest import mock
import _util

DEADLINE, PAUSE, BOUND = 0.3, 0.03, 1.3  # a trickle of 200 bytes takes 6 s; the deadline ends it by BOUND


def _load():
    return _util.load(_util.script("query.py"), "usage_query_http_request").http_request


@contextmanager
def _server(head, trickle=b""):
    """A loopback server answering one request with `head` at once, then `trickle` a byte per PAUSE."""
    listener, done = socket.create_server(("127.0.0.1", 0)), threading.Event()
    listener.settimeout(5)  # a client that never connects fails the test instead of hanging the suite

    def serve():
        with suppress(OSError), listener.accept()[0] as conn:
            request = b""
            while b"\r\n\r\n" not in request:
                request += conn.recv(4096) or b"\r\n\r\n"
            conn.sendall(head)
            for byte in trickle:
                if done.wait(PAUSE):
                    return
                conn.sendall(bytes([byte]))
    worker = threading.Thread(target=serve)
    worker.start()
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}/"
    finally:
        done.set()
        listener.close()
        worker.join()


def _head(status, length):
    return f"HTTP/1.1 {status}\r\nContent-Length: {length}\r\nLocation: /\r\nConnection: close\r\n\r\n".encode()


def test_a_body_reads_whole_up_to_the_cap_and_one_byte_over_is_refused_unread_past_it(tmp):
    del tmp
    http = _load()
    assert Path(http.__file__).samefile(_util.script("http_request.py")), "not this checkout's http_request"
    assert http.MAX_BODY == 1048576 and issubclass(http.BodyTooLarge, ValueError)
    loads, real = [], ssl.SSLContext.load_default_certs
    with mock.patch.object(ssl.SSLContext, "load_default_certs", lambda context, *args: loads.append(context) or real(context, *args)):
        with _server(_head("200 OK", http.MAX_BODY) + b"a" * http.MAX_BODY) as url, http.urlopen(url, timeout=5) as response:
            assert http.read(response) == b"a" * http.MAX_BODY
        for status, extra in (("200 OK", 1), ("500 Internal Server Error", 100)):
            with _server(_head(status, http.MAX_BODY + extra) + b"a" * (http.MAX_BODY + extra)) as url:
                try:
                    response = inner = http.urlopen(url, timeout=5)
                except urllib.error.HTTPError as error:
                    response, inner = error, error.fp
                with response:
                    with suppress(http.BodyTooLarge):
                        http.read(response)
                        raise AssertionError(f"{status}: an over-cap body was read")
                    assert inner.length == extra - 1, (status, inner.length)
        with _server(_head("302 Found", http.MAX_BODY + 100) + b"a" * (http.MAX_BODY + 100)) as url, suppress(http.BodyTooLarge):
            http.urlopen(url, timeout=5)  # urllib reads a redirect's body before following it
            raise AssertionError("a redirect's over-cap body was read")
    assert len(loads) <= 1, f"the default TLS context was built {len(loads)} times for 4 requests"


def test_trickled_headers_a_trickled_body_and_a_stalled_lookup_fail_at_the_deadline(tmp):
    del tmp
    http = _load()
    stalled = mock.patch.object(http.socket, "getaddrinfo", side_effect=lambda *_: time.sleep(BOUND + 1) or [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 9))])
    read_deadline_only = mock.patch.object(http, "_remaining", lambda deadline, real=http._remaining: real(deadline) if traceback.extract_stack(limit=2)[0].name == "readinto" else BOUND)  # a loaded machine can pass DEADLINE before sending
    headers, body = _server(b"", b"HTTP/1.1 200 OK\r\n" + b"X: y\r\n" * 33), _server(_head("200 OK", 200), b"a" * 200)
    for case, server, patch in (("headers", headers, read_deadline_only), ("body", body, read_deadline_only), ("lookup", nullcontext("http://127.0.0.1:9/"), stalled)):
        with patch, server as url:
            started = time.monotonic()
            try:
                with http.urlopen(url, timeout=DEADLINE) as response:
                    http.read(response)
                raise AssertionError(f"{case}: no timeout")
            except (TimeoutError, urllib.error.URLError) as error:  # only the lookup stalls before sending; the message is built only on a failure
                assert isinstance(getattr(error, "reason", error), TimeoutError) and http.never_sent(error) is (patch is stalled), f"{case}: {''.join(traceback.format_exception(error))}"
            assert time.monotonic() - started < BOUND, (case, time.monotonic() - started)


def test_only_a_failure_before_the_request_was_handed_over_counts_as_never_sent(tmp):
    del tmp
    http, unsent = _load(), urllib.error.URLError
    before = [TimeoutError("timed out"), socket.gaierror(-2, "Name or service not known"), ConnectionRefusedError(111, "Connection refused")]
    before += [OSError(code, "unreachable") for code in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN, errno.EHOSTDOWN)]
    after = [TimeoutError("The read operation timed out"), unsent(ConnectionResetError(104, "reset")), unsent(OSError(errno.EACCES, "denied")), unsent("network unreachable"), RuntimeError("boom")]
    after += [urllib.error.HTTPError("https://token.invalid/", 400, "Bad Request", {}, None), unsent(ssl.SSLError("handshake"))]
    assert [error for error in map(unsent, before) if not http.never_sent(error)] == [], "a failure before sending stayed an error"
    assert [error for error in after if http.never_sent(error)] == [], "a failure that may have sent the token counts as never sent"


if __name__ == "__main__":
    raise SystemExit(_util.runner(_util.collect(globals()), tmp_prefix="usagequeryhttprequest_"))
