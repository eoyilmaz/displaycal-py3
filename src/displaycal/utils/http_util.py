"""Utility functions for HTTP requests.

It includes functions to request data from an HTTP host, to post fields and
files to it and to encode data for multipart form submissions.
"""
# http://code.activestate.com/recipes/146306-http-client-to-post-using-multipartform-data/

from __future__ import annotations

import http.client
import mimetypes
import platform
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

import distro

from displaycal import localization as lang
from displaycal.meta import NAME as APPNAME
from displaycal.meta import VERSION_STRING
from displaycal.utils.strings import safe_str, universal_newlines

if sys.platform == "win32":
    from displaycal.system.windows.util import win_ver


def post_multipart(
    host: str,
    selector: str,
    fields: list | tuple,
    files: list | tuple,
    charset: str = "utf-8",
) -> bytes:
    """Post fields and files to an http host as multipart/form-data.

    Args:
        host: The host to post to.
        selector: The URL path to post to.
        fields: A sequence of (name, value) elements for regular form fields.
        files: A sequence of (name, filename, value) elements for data to be
            uploaded as files.
        charset: The character set to use for encoding the fields and files.

    Returns:
        bytes: The server's response page.
    """
    content_type, body = encode_multipart_formdata(fields, files, charset)
    h = http.client.HTTPConnection(host)
    h.putrequest("POST", selector)
    h.putheader("Content-Type", content_type)
    h.putheader("Content-Length", str(len(body)))
    h.endheaders()
    h.send(body)
    resp = h.getresponse()
    return resp.read()


def encode_multipart_formdata(
    fields: tuple | list, files: tuple | list, charset: str = "utf-8"
) -> tuple[bytes, bytes]:
    """Encode fields and files for multipart/form-data.

    Args:
        fields (tuple | list): A sequence of (name, value) elements for regular
            form fields.
        files (tuple | list): A sequence of (name, filename, value) elements
            for data to be uploaded as files.
        charset (str): The character set to use for encoding the fields and
            files.

    Returns:
        tuple[bytes, bytes]: The content type and the body. Ready for
            http.client.HTTP instance.
    """
    boundary = b"----DisplayCAL-" + uuid.uuid4().hex.encode("ascii")
    crlf = b"\r\n"
    l = []
    for key, value in fields:
        if isinstance(key, str):
            key = key.encode(charset)
        if isinstance(value, str):
            value = value.encode(charset)

        l.append(b"--" + boundary)
        l.append(b'Content-Disposition: form-data; name="' + key + b'"')
        l.append(b"Content-Type: text/plain; charset=" + charset.encode(charset))
        l.append(b"")
        l.append(value)

    for key, filename, value in files:
        if isinstance(key, str):
            key = key.encode(charset)
        if isinstance(filename, str):
            filename = filename.encode(charset)
        if isinstance(value, str):
            value = value.encode(charset)

        l.append(b"--" + boundary)
        l.append(
            b'Content-Disposition: form-data; name="'
            + key
            + b'"; filename="'
            + filename
            + b'"'
        )
        l.append(b"Content-Type: " + get_content_type(filename).encode(charset))
        l.append(b"")
        l.append(value)

    l.append(b"--" + boundary + b"--")
    l.append(b"")
    body = crlf.join(l)
    content_type = b"multipart/form-data; boundary=" + boundary

    return content_type, body


def get_content_type(filename: str | bytes) -> str:
    """Get the content type of a file based on its filename.

    Args:
        filename (str | bytes): The filename to get the content type for.

    Returns:
        str: The content type of the file.
    """
    if isinstance(filename, bytes):
        filename = filename.decode("utf-8")
    return mimetypes.guess_type(filename)[0] or "application/octet-stream"


def get_default_headers():
    """Get default headers for HTTP request."""
    if sys.platform == "darwin":
        # Python's platform.platform output is useless under Mac OS X
        # (e.g. 'Darwin-15.0.0-x86_64-i386-64bit' for Mac OS X 10.11 El Capitan)
        oscpu = f"Mac OS X {platform.mac_ver()[0]}; {platform.mac_ver()[-1]}"
    elif sys.platform == "win32":
        machine = platform.machine()
        oscpu = "{}; {}".format(
            safe_str(" ".join([v for v in win_ver() if v]), "ASCII", "asciize"),
            {"AMD64": "x86_64"}.get(machine, machine),
        )
    else:
        # Linux
        oscpu = (
            f"{distro.id()} {distro.version()} {distro.codename()}; "
            f"{platform.machine()}"
        )
    return {
        "User-Agent": f"{APPNAME}/{VERSION_STRING} ({oscpu})",
        "Accept-Language": f"{lang.getcode()},*;q=0.5",
    }


def http_request(
    domain,
    request_type="GET",
    path="",
    params=None,
    files=None,
    headers=None,
    charset="UTF-8",
    failure_msg="",
):
    """Send an HTTP request.

    Args:
        domain (str): The domain to connect to.
        request_type (str): The HTTP method.
        path (str): The path to request.
        params (dict | None): The parameters to send.
        files (list | None): The files to upload.
        headers (dict | None): The headers, or None for the default ones.
        charset (str): The encoding of the parameters.
        failure_msg (str): Text to put in front of the logged error message.

    Returns:
        http.client.HTTPResponse | bool: The response, or False if the request
            failed. The error is only logged, showing it is up to the caller.
    """
    if params is None:
        params = {}
    if files:
        content_type, params = encode_multipart_formdata(iter(params.items()), files)
    else:
        for key in params:
            params[key] = safe_str(params[key], charset)
        params = urllib.parse.urlencode(params)
    if headers is None:
        headers = get_default_headers()
        if request_type == "GET":
            path += "?" + params
            params = None
        elif files:
            headers.update(
                {"Content-Type": content_type, "Content-Length": str(len(params))}
            )
        else:
            headers.update(
                {
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "text/plain",
                }
            )
    conn = http.client.HTTPConnection(domain)
    try:
        conn.request(request_type, path, params, headers)
        resp = conn.getresponse()
    except (OSError, http.client.HTTPException) as exception:
        msg = " ".join(
            [
                failure_msg,
                lang.getstr(
                    "connection.fail", " ".join([str(arg) for arg in exception.args])
                ),
            ]
        ).strip()
        print(msg)
        return False
    if resp.status >= 400:
        uri = "http://" + domain + path
        msg = (
            " ".join(
                [
                    failure_msg,
                    lang.getstr(
                        "connection.fail.http",
                        " ".join([str(resp.status), resp.reason]),
                    ),
                ]
            ).strip()
            + "\n"
            + uri
        )
        print(msg)
        html = universal_newlines(resp.read().strip())
        html = re.sub(
            re.compile(r"<script.*?</script>", re.I | re.S),
            "<!-- SCRIPT removed -->",
            html,
        )
        html = re.sub(
            re.compile(r"<style.*?</style>", re.I | re.S),
            "<!-- STYLE removed -->",
            html,
        )
        print(html)
        return False
    return resp
