#!/usr/bin/env python3
"""Provider requests end by a total deadline and refuse a body over the byte cap."""
import errno
import os
import time
import socket
import ssl
import threading
import traceback
import urllib.error
from contextlib import contextmanager, nullcontext, suppress
from unittest import mock
import _util

DEADLINE, PAUSE, BOUND = 0.3, 0.03, 1.3  # a trickle of 200 bytes takes 6 s; the deadline ends it by BOUND
_KEY, _TLS_SERVER, _TLS_CLIENT = os.urandom(32), ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER), ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # https on a key drawn per run: no certificate to commit
_TLS_SERVER.set_psk_server_callback(lambda _: _KEY)
_TLS_CLIENT.set_psk_client_callback(lambda _: ("usage-query", _KEY))  # a TLS 1.3 handshake fails with no identity


def _load():
    return _util.load(_util.script("query.py"), "usage_query_http_request").http_request


@contextmanager
def _server(head, trickle=b"", tls=None, seen=None):
    """A loopback server answering one request with `head` at once, then `trickle` a byte per PAUSE: plain http on None, https on the `tls` context, or on False a bare socket that speaks TLS bytes to the client without ever handshaking; the request lands in `seen`."""
    listener, done, seen = socket.create_server(("127.0.0.1", 0)), threading.Event(), [] if seen is None else seen
    listener.settimeout(5)  # a client that never connects fails the test instead of hanging the suite

    def serve():
        with suppress(OSError), listener.accept()[0] as raw, (tls.wrap_socket(raw, server_side=True) if tls else raw) as conn:
            request = b""
            while tls is not False and b"\r\n\r\n" not in request:  # on False skip reading: the handshake bytes go out the moment the client connects, not after its ClientHello
                request += conn.recv(4096) or b"\r\n\r\n"
            seen.append(request)
            conn.sendall(head)
            for byte in trickle:
                if done.wait(PAUSE):
                    return
                conn.sendall(bytes([byte]))
    (worker := threading.Thread(target=serve)).start()
    try:
        yield f"{'http' if tls is None else 'https'}://127.0.0.1:{listener.getsockname()[1]}/"
    finally:
        done.set()
        listener.close()
        worker.join()


def _head(status, length, location="/"):
    return f"HTTP/1.1 {status}\r\nContent-Length: {length}\r\nLocation: {location}\r\nConnection: close\r\n\r\n".encode()


@contextmanager
def _redirecting(target, status="302 Found", tls=None, seen=None):
    with target as location, _server(_head(status, 0, location), tls=tls, seen=seen) as url:
        yield url


def test_a_body_reads_whole_up_to_the_cap_and_one_byte_over_is_refused_unread_past_it(tmp):
    http = _load()
    assert os.path.samefile(http.__file__, _util.script("http_request.py")), "not this checkout's http_request"
    assert http.MAX_BODY == 1048576 and issubclass(http.BodyTooLarge, ValueError), "the cap or its exception type changed"
    loads, counted = [], mock.patch.object(ssl.SSLContext, "load_default_certs", lambda context, *args, real=ssl.SSLContext.load_default_certs: loads.append(context) or real(context, *args))
    psk = mock.patch.object(http, "_tls_context", lambda: _TLS_CLIENT)
    for tls, patch in ((None, counted), (_TLS_SERVER, psk)):
        with patch:
            with _server(_head("200 OK", http.MAX_BODY) + b"a" * http.MAX_BODY, tls=tls) as url, http.urlopen(url, timeout=5) as response:
                assert http.read(response) == b"a" * http.MAX_BODY
            for status, extra, hop in (("200 OK", 1, lambda target: target), ("500 Internal Server Error", 100, lambda target: target), ("200 OK", 100, _redirecting)):
                with hop(_server(_head(status, http.MAX_BODY + extra) + b"a" * (http.MAX_BODY + extra), tls=tls)) as url:
                    try:
                        response = inner = http.urlopen(url, timeout=5)
                    except urllib.error.HTTPError as error:
                        response, inner = error, error.fp
                    with response, suppress(http.BodyTooLarge):
                        http.read(response)
                        raise AssertionError(f"{url} {status}: an over-cap body was read")
                    assert inner.length == extra - 1, (url, status, inner.length)
            with _server(_head("302 Found", http.MAX_BODY + 100) + b"a" * (http.MAX_BODY + 100), tls=tls) as url, mock.patch.object(http.urllib.request.HTTPRedirectHandler, "http_error_302", autospec=True, side_effect=http.urllib.request.HTTPRedirectHandler.http_error_302) as redirect, suppress(http.BodyTooLarge):
                http.urlopen(url, timeout=5)  # urllib reads a redirect's body before following it
                raise AssertionError(f"{url}: a redirect's over-cap body was read")
            assert redirect.call_args.args[2].isclosed(), f"{url}: the refused redirect body left its response open"  # args: handler, request, response
    assert len(loads) <= 1, f"the default TLS context was built {len(loads)} times over the plain-http pass's urlopen calls"


def test_a_stalled_lookup_and_a_trickled_handshake_headers_or_body_fail_at_the_deadline(tmp):
    http = _load()
    stalled = mock.patch.object(http.socket, "getaddrinfo", side_effect=lambda *_: time.sleep(BOUND + 1) or [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 9))])
    lax_connect = mock.patch.object(socket.socket, "connect", lambda sock, target, real=socket.socket.connect: real(sock, target) or sock.settimeout(BOUND))  # only the handshake's own share of the deadline can end it in time
    read_deadline_only = mock.patch.object(http, "_remaining", lambda deadline, real=http._remaining: real(deadline) if traceback.extract_stack(limit=2)[0].name == "readinto" else BOUND)  # a loaded machine can pass DEADLINE before sending
    trickles = [(case, _server(head, trickle, tls), read_deadline_only) for tls in (None, _TLS_SERVER) for case, head, trickle in (("headers", b"", b"HTTP/1.1 200 OK\r\n" + b"X: y\r\n" * 33), ("body", _head("200 OK", 200), b"a" * 200))]
    for case, server, patch in [*trickles, ("lookup", nullcontext("http://127.0.0.1:9/"), stalled), ("handshake", _server(b"", b"\x16\x03\x03\x40\x00" + bytes(195), False), lax_connect), ("redirect target's body", _redirecting(_server(_head("200 OK", 200), b"a" * 200)), read_deadline_only)]:
        with mock.patch.object(http, "_tls_context", lambda: _TLS_CLIENT), patch, server as url:
            started = time.monotonic()
            try:
                with http.urlopen(url, timeout=DEADLINE) as response:
                    http.read(response)
                raise AssertionError(f"{case} {url}: no timeout")
            except Exception as error:  # any failure, the missing timeout included, fails with its case; only a timeout passes (the lookup's and the handshake's arrive in a URLError)
                assert (elapsed := time.monotonic() - started) < BOUND and isinstance(getattr(error, "reason", error), TimeoutError) and http.never_sent(error) is (patch is not read_deadline_only), f"{case} {url} after {elapsed:.2f} s: {''.join(traceback.format_exception(error))}"


def test_a_redirect_to_another_origin_carries_no_credential_and_one_within_it_keeps_them(tmp):
    http, sent = _load(), {"Authorization": "Bearer test-token", "ChatGPT-Account-Id": "test-account"}
    for old, new, kept in (("https://a.test/", "http://a.test/", False), ("https://a.test:8443/", "http://a.test:8443/", False), ("https://a.test/", "https://a.test:8443/", False), ("http://a.test/", "http://b.test/", False), ("https://A.test/x", "https://a.test:443/y", True), ("http://a.test:80/", "http://a.TEST/z", True)):
        assert http._RedirectHandler().redirect_request(request := http.urllib.request.Request(old, headers=sent), None, 302, "Found", {}, new).headers == (request.headers if kept else {}), (old, new, kept)
    for tls, data, status in ((None, None, "301 Moved Permanently"), (_TLS_SERVER, b"", "302 Found"), (None, b"", "303 See Other")):
        with mock.patch.object(http, "_tls_context", lambda: _TLS_CLIENT), mock.patch.object(http, "_connection", wraps=http._connection) as connection, _redirecting(_server(_head("200 OK", 2) + b"ok", seen=(seen := [])), status, tls, seen) as url, http.urlopen(http.urllib.request.Request(url, data, sent), timeout=5) as response:
            assert http.read(response) == b"ok" and [(b"test-token" in got, b"test-account" in got, got[:4]) for got in seen] == [(True, True, b"GET " if data is None else b"POST"), (False, False, b"GET ")] and [call.args[1] for call in connection.call_args_list] == [connection.call_args.args[1]] * 2, (status, seen, connection.call_args_list)  # one deadline over both hops
    try:
        raise AssertionError(f"a redirect to ftp, outside the deadline, was followed: {http._RedirectHandler().redirect_request(http.urllib.request.Request('https://a.test/', headers=sent), None, 302, 'Found', {}, 'ftp://a.test/')}")
    except urllib.error.HTTPError as refused:
        refused.close()


def test_only_a_failure_before_the_request_was_handed_over_counts_as_never_sent(tmp):
    http, unsent = _load(), urllib.error.URLError
    before = [TimeoutError("timed out"), socket.gaierror(-2, "Name or service not known"), ConnectionRefusedError(111, "Connection refused"), *(OSError(code, "unreachable") for code in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN, errno.EHOSTDOWN))]
    assert [error for error in map(unsent, before) if not http.never_sent(error)] == [], "a failure before sending stayed an error"
    with urllib.error.HTTPError("https://token.invalid/", 400, "Bad Request", {}, None) as rejected:
        after = [TimeoutError("The read operation timed out"), unsent(ConnectionResetError(104, "reset")), unsent(OSError(errno.EACCES, "denied")), unsent("network unreachable"), RuntimeError("boom"), rejected, unsent(ssl.SSLError("handshake"))]
        assert [error for error in after if http.never_sent(error)] == [], "a failure that may have sent the token counts as never sent"
