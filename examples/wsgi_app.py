"""Handle form submissions and file uploads in a WSGI application.

`parse_form_data` reads the whole request and returns the text fields and the
file uploads. Small uploads stay in memory, large ones are spooled to
temporary files.

    python examples/wsgi_app.py
    curl -F name=kirimi -F upload=@README.md http://127.0.0.1:8000/

Any WSGI server works, for example `gunicorn examples.wsgi_app:app`.
"""

from __future__ import annotations

import json
import tempfile
import uuid
from collections.abc import Iterable
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING
from wsgiref.simple_server import make_server

from kirimi import MultipartError, is_form_request, parse_form_data

if TYPE_CHECKING:
    from wsgiref.types import StartResponse, WSGIEnvironment

UPLOAD_DIR = Path(tempfile.gettempdir()) / "kirimi-uploads"


def app(environ: WSGIEnvironment, start_response: StartResponse) -> Iterable[bytes]:
    if environ["REQUEST_METHOD"] != "POST" or not is_form_request(environ):
        return respond(start_response, HTTPStatus.BAD_REQUEST, {"error": "Expected a form"})

    try:
        forms, files = parse_form_data(
            environ,
            # By default, errors are suppressed and the fields parsed so far
            # are returned. Raise them instead to reject malformed requests.
            ignore_errors=False,
            part_limit=16,  # Number of parts
            memory_limit=1024 * 1024,  # In-memory parts in total
            disk_limit=100 * 1024 * 1024,  # Spooled parts in total
        )
    except MultipartError as e:
        # Every MultipartError has a suitable status code: 413 for exceeded
        # limits, 415 for malformed input.
        return respond(start_response, HTTPStatus(e.http_status), {"error": str(e)})

    saved = []
    UPLOAD_DIR.mkdir(exist_ok=True)
    try:
        for field, part in files.iterallitems():
            # Never use the client's filename as a path.
            path = UPLOAD_DIR / uuid.uuid4().hex
            part.save_as(path)
            saved.append(
                {
                    "field": field,
                    "filename": part.filename,
                    "content_type": part.content_type,
                    "size": part.size,
                    "saved_as": str(path),
                }
            )
    finally:
        # Release memory buffers and delete temporary files.
        for _, part in files.iterallitems():
            part.close()

    return respond(start_response, HTTPStatus.OK, {"fields": forms.dict, "files": saved})


def respond(start_response: StartResponse, status: HTTPStatus, body: object) -> list[bytes]:
    data = json.dumps(body, indent=2).encode() + b"\n"
    start_response(
        f"{status.value} {status.phrase}",
        [("Content-Type", "application/json"), ("Content-Length", str(len(data)))],
    )
    return [data]


if __name__ == "__main__":
    with make_server("127.0.0.1", 8000, app) as server:
        print("Listening on http://127.0.0.1:8000/")
        server.serve_forever()
