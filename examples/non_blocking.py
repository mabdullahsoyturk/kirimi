"""Parse uploads as they arrive in an asyncio server, without buffering.

`PushMultipartParser` does no I/O: you feed it chunks of the request body and
it returns events. Uploads are processed chunk by chunk, so memory use does
not depend on their size and nothing is written to temporary files. Here file
contents are only hashed; write them to their destination instead.

The HTTP handling is deliberately minimal. In an ASGI application, feed the
parser the `body` of each `http.request` message instead.

    python examples/non_blocking.py
    curl -F name=kirimi -F upload=@README.md http://127.0.0.1:8000/
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from email.parser import BytesHeaderParser
from http import HTTPStatus

from kirimi import (
    MultipartError,
    MultipartSegment,
    ParserLimitReached,
    PushMultipartParser,
    parse_options_header,
)

CHUNK_SIZE = 64 * 1024
MAX_FIELD_SIZE = 64 * 1024


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        status, body = await handle_request(reader, writer)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError):
        status, body = HTTPStatus.BAD_REQUEST, {"error": "Malformed request"}

    data = json.dumps(body, indent=2).encode() + b"\n"
    writer.write(
        f"HTTP/1.1 {status.value} {status.phrase}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(data)}\r\n"
        f"Connection: close\r\n\r\n".encode()
        + data
    )
    await writer.drain()
    writer.close()
    await writer.wait_closed()


async def handle_request(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> tuple[HTTPStatus, object]:
    head = await reader.readuntil(b"\r\n\r\n")
    request_line, _, header_block = head.partition(b"\r\n")
    method = request_line.split(b" ", 1)[0]
    headers = BytesHeaderParser().parsebytes(header_block)

    if method != b"POST":
        return HTTPStatus.METHOD_NOT_ALLOWED, {"error": "Expected POST"}
    content_type, options = parse_options_header(headers.get("Content-Type", ""))
    boundary = options.get("boundary")
    if content_type != "multipart/form-data" or not boundary:
        return HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "Expected multipart"}
    content_length = int(headers.get("Content-Length", -1))
    if content_length < 0:
        return HTTPStatus.LENGTH_REQUIRED, {"error": "Missing Content-Length"}

    if headers.get("Expect", "").lower() == "100-continue":
        writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")

    fields: dict[str, str] = {}
    files: list[dict[str, object]] = []
    segment: MultipartSegment | None = None
    field = bytearray()
    digest = hashlib.sha256()

    try:
        # The parser stops at `content_length` bytes and raises if the
        # body ends early, or does not end where it says.
        with PushMultipartParser(
            boundary,
            content_length,
            max_segment_count=16,
            max_segment_size=100 * 1024 * 1024,
        ) as parser:
            remaining = content_length
            while not parser.closed:
                # An empty chunk (end of input) closes the parser.
                chunk = await reader.read(min(CHUNK_SIZE, remaining))
                remaining -= len(chunk)

                for event in parser.parse(chunk):
                    if isinstance(event, MultipartSegment):
                        # Start of a part, with its headers.
                        segment = event
                        field.clear()
                        digest = hashlib.sha256()
                    elif event:
                        # A chunk of the part's body.
                        if segment and segment.filename is None:
                            if len(field) + len(event) > MAX_FIELD_SIZE:
                                raise ParserLimitReached(f"Field {segment.name!r} is too large")
                            field += event
                        else:
                            digest.update(event)
                    elif segment:
                        # End of the part.
                        if segment.filename is None:
                            fields[segment.name or ""] = field.decode(errors="replace")
                        else:
                            files.append(
                                {
                                    "field": segment.name,
                                    "filename": segment.filename,
                                    "content_type": segment.content_type,
                                    "size": segment.size,
                                    "sha256": digest.hexdigest(),
                                }
                            )
    except MultipartError as e:
        # 413 for exceeded limits, 415 for malformed input.
        return HTTPStatus(e.http_status), {"error": str(e)}

    return HTTPStatus.OK, {"fields": fields, "files": files}


async def main() -> None:
    server = await asyncio.start_server(handle, "127.0.0.1", 8000)
    print("Listening on http://127.0.0.1:8000/")
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
