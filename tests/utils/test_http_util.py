import http.client
import re
from email import policy
from email.parser import BytesParser
from uuid import UUID

from displaycal.utils import http_util as util_http


def test_multipart_boundary_uses_header_safe_bytes(monkeypatch):
    identifier = UUID(bytes=b"\r\n" + bytes(range(14)))
    monkeypatch.setattr(util_http.uuid, "uuid1", lambda: identifier)
    monkeypatch.setattr(util_http.uuid, "uuid4", lambda: identifier)
    payload = b"\x00\xff binary LUT"

    content_type, body = util_http.encode_multipart_formdata(
        [("preset", "one")], [("file", "test.3dl", payload)]
    )

    connection = http.client.HTTPConnection("localhost")
    connection.putrequest("POST", "/")
    connection.putheader("Content-Type", content_type)
    _, boundary = content_type.split(b"boundary=", 1)
    assert re.fullmatch(rb"[A-Za-z0-9-]{1,70}", boundary)

    message = BytesParser(policy=policy.default).parsebytes(
        b"Content-Type: " + content_type + b"\r\n\r\n" + body
    )
    field, upload = message.iter_parts()
    assert field.get_payload(decode=True) == b"one"
    assert upload.get_filename() == "test.3dl"
    assert upload.get_payload(decode=True) == payload
