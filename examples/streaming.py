"""Process a multipart request part by part with a blocking stream.

`MultipartParser` reads from any object with a `read(size)` method and yields
each part as soon as it is complete. Small parts stay in memory, large ones
are spooled to temporary files. Here it reads directly from the socket of an
`http.server` handler.

    python examples/streaming.py
    curl -F name=kirimi -F upload=@README.md http://127.0.0.1:8000/
"""

from __future__ import annotations

import hashlib
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from kirimi import MultipartError, MultipartParser, MultipartPart, parse_options_header


class UploadHandler(BaseHTTPRequestHandler):
    # Needed to answer `Expect: 100-continue`, which curl sends for large bodies.
    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:
        # The body may not be read completely, so never reuse the connection.
        self.close_connection = True

        content_type, options = parse_options_header(self.headers.get("Content-Type", ""))
        boundary = options.get("boundary")
        if content_type != "multipart/form-data" or not boundary:
            self.respond(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "Expected multipart"})
            return
        try:
            content_length = int(self.headers.get("Content-Length", -1))
        except ValueError:
            self.respond(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length"})
            return

        parser = MultipartParser(
            self.rfile,
            boundary,
            content_length,
            part_limit=16,  # Number of parts
            spool_limit=64 * 1024,  # Parts larger than this go to temporary files
            memory_limit=1024 * 1024,  # In-memory parts in total
            disk_limit=100 * 1024 * 1024,  # Spooled parts in total
        )

        results = []
        try:
            for part in parser:
                # The request is still being received at this point: later
                # parts are parsed only when the loop asks for them.
                try:
                    if part.filename is None:
                        results.append({"field": part.name, "value": part.value})
                    else:
                        results.append(
                            {
                                "field": part.name,
                                "filename": part.filename,
                                "size": part.size,
                                "in_memory": part.is_buffered(),
                                "sha256": sha256(part),
                            }
                        )
                finally:
                    # Release the part right away, so at most one is held
                    # at a time.
                    part.close()
        except MultipartError as e:
            # 413 for exceeded limits, 415 for malformed input.
            self.respond(HTTPStatus(e.http_status), {"error": str(e)})
            return

        self.respond(HTTPStatus.OK, {"parts": results})

    def respond(self, status: HTTPStatus, body: object) -> None:
        data = json.dumps(body, indent=2).encode() + b"\n"
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def sha256(part: MultipartPart) -> str:
    # `part.file` is a BytesIO or a temporary file, positioned at the start.
    assert part.file is not None
    digest = hashlib.sha256()
    while chunk := part.file.read(64 * 1024):
        digest.update(chunk)
    return digest.hexdigest()


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", 8000), UploadHandler) as server:
        print("Listening on http://127.0.0.1:8000/")
        server.serve_forever()
