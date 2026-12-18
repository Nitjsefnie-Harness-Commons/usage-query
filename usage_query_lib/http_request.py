"""Provider HTTP requests bounded by a total deadline and a body byte cap."""
import errno
import functools
import http.client
import io
import json
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

MAX_BODY = 1048576
_CHUNK = 65536


class BodyTooLarge(ValueError):
    """Refused like a malformed body."""


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("request deadline passed")
    return left


def _resolve(host, port, deadline):
    """getaddrinfo takes no timeout, so a thread runs it."""
    found = []

    def lookup():
        try:
            found.append(socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM))
        except Exception as exc:
            found.append(exc)
    worker = threading.Thread(target=lookup, daemon=True)
    worker.start()
    worker.join(_remaining(deadline))
    if not found:
        raise TimeoutError(f"name lookup of {host} passed the request deadline")
    if isinstance(found[0], Exception):
        raise found[0]
    return found[0]


class _Reader(io.RawIOBase):
    def __init__(self, sock, deadline):
        super().__init__()
        self._sock, self._deadline = sock, deadline
        self._raw = sock.makefile("rb", buffering=0)

    def readable(self):
        return True

    def readinto(self, buffer, /):
        self._sock.settimeout(_remaining(self._deadline))
        return self._raw.readinto(buffer)

    def close(self):
        self._raw.close()
        super().close()


def _connection(base, deadline):
    class Response(http.client.HTTPResponse):
        def __init__(self, sock, *args, **kwargs):
            super().__init__(sock, *args, **kwargs)
            self.fp.close()  # the stock reader has no deadline
            self.fp = io.BufferedReader(_Reader(sock, deadline))

        _body_read = 0

        def read(self, amt=None):  # shortcut: readinto/readline are uncapped; nothing here calls them
            left = MAX_BODY + 1 - self._body_read
            data = super().read(left if amt is None or amt < 0 else min(amt, left))
            self._body_read += len(data)
            if self._body_read > MAX_BODY:
                self.close()  # urllib's redirect handler leaves it open when this raises
                raise BodyTooLarge(f"response body over {MAX_BODY} bytes")
            return data

    class Connection(base):
        response_class = Response

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._create_connection = self._connect  # http.client's private connect hook

        def _connect(self, address, _timeout, source_address=None):
            host, port = address
            error = OSError(f"no address for {host}")
            for family, kind, proto, _, target in _resolve(host, port, deadline):
                sock = socket.socket(family, kind, proto)
                try:
                    sock.settimeout(_remaining(deadline))
                    if source_address:
                        sock.bind(source_address)
                    sock.connect(target)
                    sock.settimeout(_remaining(deadline))  # the TLS handshake's total
                    return sock
                except OSError as exc:
                    sock.close()
                    error = exc
            raise error

        def connect(self):
            super().connect()
            self.sock.settimeout(_remaining(deadline))

        def send(self, data):
            if self.sock is not None:
                self.sock.settimeout(_remaining(deadline))
            super().send(data)
    return Connection


class _Bounded(urllib.request.AbstractHTTPHandler):
    def __init__(self, deadline, **kwargs):
        super().__init__(**kwargs)
        self.deadline = deadline

    def do_open(self, http_class, req, **http_conn_args):
        return super().do_open(_connection(http_class, self.deadline), req, **http_conn_args)


class _HTTPHandler(_Bounded, urllib.request.HTTPHandler):
    pass


class _HTTPSHandler(_Bounded, urllib.request.HTTPSHandler):
    pass


@functools.cache
def _tls_context():
    """Built once a process: loading the CA store takes about 20 ms."""
    context = ssl.create_default_context()
    context.set_alpn_protocols(["http/1.1"])
    return context


def _origin(url):
    parts = urllib.parse.urlsplit(url)  # lowercases the scheme and host
    return parts.scheme, parts.hostname, parts.port or {"http": 80, "https": 443}.get(parts.scheme)


_CREDENTIAL_HEADERS = ("Authorization", "Chatgpt-account-id")  # every credential header a caller sends, named as Request capitalizes it: a new one goes here or it follows a redirect to another origin


class _RedirectHandler(urllib.request.HTTPRedirectHandler):
    """Drops the credential headers when a redirect leaves the request's origin, and refuses one off http(s)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if (origin := _origin(newurl))[0] not in ("http", "https"):  # urllib would follow ftp, outside the deadline
            raise urllib.error.HTTPError(newurl, code, f"{msg} - Redirection to url '{newurl}' is not allowed", headers, fp)
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None and origin != _origin(req.full_url):
            for name in _CREDENTIAL_HEADERS:
                redirected.remove_header(name)
        return redirected


def urlopen(request, timeout):
    """urlopen whose whole request ends `timeout` s from now."""
    deadline = time.monotonic() + timeout
    opener = urllib.request.build_opener(_HTTPHandler(deadline), _HTTPSHandler(deadline, context=_tls_context()), _RedirectHandler())
    return opener.open(request, timeout=timeout)


def read(response):
    """The body, refused past MAX_BODY bytes."""
    body = bytearray()
    while chunk := response.read(min(_CHUNK, MAX_BODY + 1 - len(body))):
        body += chunk
        if len(body) > MAX_BODY:
            raise BodyTooLarge(f"response body over {MAX_BODY} bytes")
    return bytes(body)


_UNREACHABLE = {errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN, errno.EHOSTDOWN}


def never_sent(error) -> bool:
    """urllib wraps only lookup, connect, TLS and send failures in URLError; a response-read timeout stays bare."""
    if isinstance(error, urllib.error.HTTPError) or not isinstance(error, urllib.error.URLError):
        return False
    reason = error.reason
    return isinstance(reason, (TimeoutError, socket.gaierror, ConnectionRefusedError)) or (isinstance(reason, OSError) and reason.errno in _UNREACHABLE)


def load_json(request, timeout):
    with urlopen(request, timeout=timeout) as response:
        return json.loads(read(response).decode("utf-8", errors="replace"))
