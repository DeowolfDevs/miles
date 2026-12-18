"""Tiny HTTP helpers on the standard library, so the package needs no installs."""

import json
import ssl
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = "Miles-Assistant/0.1 (+https://github.com/DeowolfDevs/miles)"


class HttpError(Exception):
    def __init__(self, status, body, url=""):
        self.status = status
        self.body = body
        super().__init__(f"HTTP {status}: {body[:300]}")


def _context():
    try:
        import certifi  # present in the packaged app; system store otherwise
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


_CTX = None


def request(method, url, *, json_body=None, data=None, headers=None, timeout=60, raw=False):
    global _CTX
    if _CTX is None:
        _CTX = _context()
    hdrs = {"User-Agent": USER_AGENT}
    hdrs.update(headers or {})
    body = data
    if json_body is not None:
        body = json.dumps(json_body).encode()
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_CTX) as resp:
            content = resp.read()
            if raw:
                return content, resp.headers
            text = content.decode("utf-8", errors="replace")
            return json.loads(text) if text.strip() else {}
    except urllib.error.HTTPError as e:
        raise HttpError(e.code, e.read().decode("utf-8", errors="replace"), url) from None


def get_json(url, **kw):
    return request("GET", url, **kw)


def post_json(url, body, **kw):
    return request("POST", url, json_body=body, **kw)


def qs(params):
    return urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})


def multipart(fields, files):
    """Build a multipart/form-data body. files: {name: (filename, bytes, content_type)}"""
    boundary = "----miles" + __import__("uuid").uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    for k, (fname, content, ctype) in files.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; filename="{fname}"\r\n'
                     f'Content-Type: {ctype}\r\n\r\n'.encode() + content + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"
