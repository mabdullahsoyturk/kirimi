"""A drop-in replacement for Starlette's MultiPartParser, backed by kirimi.

`install()` replaces the parser that `starlette.requests.Request.form()` uses,
so FastAPI endpoints with `Form()` and `File()` parameters use kirimi without
any change. The result is the same as with Starlette's parser: fields are
`str`, files are `UploadFile`s backed by a `SpooledTemporaryFile` that rolls
over to disk at 1 MB, and file data is written in a thread pool once it is on
disk. Only the parsing differs, so the benchmark compares parsers, not
different ways of handling uploads.
"""

import codecs
from collections.abc import AsyncGenerator
from tempfile import SpooledTemporaryFile

import starlette.requests
from starlette.datastructures import FormData, Headers, UploadFile
from starlette.formparsers import MultiPartException

from kirimi import MultipartError, MultipartSegment, PushMultipartParser, parse_options_header


def _decode(value: bytes, charset: str) -> str:
    # Same as starlette.formparsers._user_safe_decode.
    try:
        return value.decode(charset)
    except (UnicodeDecodeError, LookupError):
        return value.decode("latin-1")


class KirimiMultiPartParser:
    spool_max_size = 1024 * 1024
    max_part_size = 1024 * 1024

    def __init__(
        self,
        headers: Headers,
        stream: AsyncGenerator[bytes, None],
        *,
        max_files: int | float = 1000,
        max_fields: int | float = 1000,
        max_part_size: int = 1024 * 1024,
    ) -> None:
        self.headers = headers
        self.stream = stream
        self.max_files = max_files
        self.max_fields = max_fields
        self.max_part_size = max_part_size

    async def parse(self) -> FormData:
        _, params = parse_options_header(self.headers["Content-Type"])
        charset = params.get("charset", "utf-8")
        try:
            charset = codecs.lookup(charset).name
        except LookupError:
            charset = "latin-1"
        boundary = params.get("boundary")
        if not boundary:
            raise MultiPartException("Missing boundary in multipart.")

        items: list[tuple[str, str | UploadFile]] = []
        to_close: list[SpooledTemporaryFile[bytes]] = []
        files = fields = 0
        name = ""
        upload: UploadFile | None = None
        data = bytearray()
        try:
            with PushMultipartParser(boundary) as parser:
                async for chunk in self.stream:
                    if parser.closed:
                        continue
                    for event in parser.parse(chunk):
                        if isinstance(event, MultipartSegment):
                            if event.name is None:
                                raise MultiPartException(
                                    'The Content-Disposition header field "name" must be provided.'
                                )
                            name = event.name
                            if event.filename is None:
                                fields += 1
                                if fields > self.max_fields:
                                    raise MultiPartException(
                                        f"Too many fields. Maximum number of fields is {self.max_fields}."
                                    )
                                upload = None
                                data.clear()
                            else:
                                files += 1
                                if files > self.max_files:
                                    raise MultiPartException(
                                        f"Too many files. Maximum number of files is {self.max_files}."
                                    )
                                tempfile = SpooledTemporaryFile(max_size=self.spool_max_size)
                                to_close.append(tempfile)
                                upload = UploadFile(
                                    file=tempfile,  # ty: ignore[invalid-argument-type]
                                    size=0,
                                    filename=event.filename,
                                    # Raw header bytes as received, like Starlette.
                                    headers=Headers(
                                        raw=[
                                            (k.lower().encode(), v.encode())
                                            for k, v in event.headerlist
                                        ]
                                    ),
                                )
                        elif event:
                            if upload is None:
                                if len(data) + len(event) > self.max_part_size:
                                    raise MultiPartException(
                                        f"Part exceeded maximum size of {int(self.max_part_size / 1024)}KB."
                                    )
                                data += event
                            else:
                                await upload.write(event)
                        elif upload is None:
                            items.append((name, _decode(bytes(data), charset)))
                        else:
                            await upload.seek(0)
                            items.append((name, upload))
        except BaseException as exc:
            for file in to_close:
                file.close()
            if isinstance(exc, MultipartError):
                raise MultiPartException("Invalid multipart data.") from exc
            raise
        return FormData(items)


def install() -> None:
    starlette.requests.MultiPartParser = KirimiMultiPartParser  # ty: ignore[invalid-assignment]
