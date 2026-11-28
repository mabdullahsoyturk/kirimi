"""Upload endpoints that stream files to GridFS while the body arrives.

The form-based endpoints in main.py receive `UploadFile`s: Starlette first
parses the whole body, spooling files to memory (up to 1 MB) or disk, and the
endpoint then reads them back and copies them to GridFS. Here the endpoints
read the request body themselves with kirimi's `PushMultipartParser`:

- file data is hashed and written to GridFS, 255 KB chunk by 255 KB chunk,
  as it arrives, with no temporary file and no second pass;
- the token is checked and the avatar's Content-Type is rejected before the
  file is read, not after;
- the text fields are validated with the same rules as the form-based
  endpoints (pydantic models), and an upload whose fields turn out to be
  invalid is deleted again.

pymongo's GridIn buffers up to 32 MB before writing chunks, so GridFSWriter
writes them itself, in the format GridFS readers expect.
"""

import hashlib
from datetime import UTC, datetime
from typing import Annotated, Any

from bson import Int64, ObjectId
from common import User, db
from fastapi import APIRouter, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field, ValidationError

from kirimi import MultipartError, MultipartSegment, PushMultipartParser, parse_options_header

GRIDFS_CHUNK_SIZE = 255 * 1024  # GridFS default
MAX_FIELD_SIZE = 1024 * 1024  # Starlette's default max_part_size
IMAGE_TYPES = ("image/jpeg", "image/png", "image/webp")

router = APIRouter()


class GridFSWriter:
    """Write a GridFS file chunk by chunk, hashing it on the way."""

    def __init__(self, filename: str, metadata: dict[str, Any]) -> None:
        self.id = ObjectId()
        self.filename = filename
        self.metadata = metadata
        self.size = 0
        self.digest = hashlib.sha256()
        self._buffer = bytearray()
        self._chunks = 0

    async def _flush(self, data: bytes) -> None:
        await db.fs.chunks.insert_one({"files_id": self.id, "n": self._chunks, "data": data})
        self._chunks += 1

    async def write(self, data: bytes) -> None:
        self.digest.update(data)
        self.size += len(data)
        self._buffer += data
        while len(self._buffer) >= GRIDFS_CHUNK_SIZE:
            await self._flush(bytes(self._buffer[:GRIDFS_CHUNK_SIZE]))
            del self._buffer[:GRIDFS_CHUNK_SIZE]

    async def close(self) -> None:
        if self._buffer:
            await self._flush(bytes(self._buffer))
            self._buffer.clear()
        await db.fs.files.insert_one(
            {
                "_id": self.id,
                "length": Int64(self.size),
                "chunkSize": GRIDFS_CHUNK_SIZE,
                "uploadDate": datetime.now(UTC),
                "filename": self.filename,
                "metadata": self.metadata,
            }
        )

    async def abort(self) -> None:
        await db.fs.chunks.delete_many({"files_id": self.id})
        await db.fs.files.delete_one({"_id": self.id})


def _decode(value: bytes) -> str:
    # As Starlette does for form fields.
    try:
        return value.decode()
    except UnicodeDecodeError:
        return value.decode("latin-1")


async def parse(
    request: Request, user: str, file_field: str, images_only: bool = False
) -> tuple[dict[str, list[str]], GridFSWriter | None]:
    """Parse a multipart body; store the file in `file_field` on the way."""
    mime, params = parse_options_header(request.headers.get("content-type", ""))
    boundary = params.get("boundary")
    if mime != "multipart/form-data" or not boundary:
        raise HTTPException(400, "Expected multipart/form-data")
    content_length = int(request.headers.get("content-length", -1))

    fields: dict[str, list[str]] = {}
    upload: GridFSWriter | None = None
    current: GridFSWriter | None = None  # the file being received
    name = ""
    data = bytearray()
    try:
        with PushMultipartParser(boundary, content_length, max_segment_count=64) as parser:
            async for chunk in request.stream():
                if parser.closed:
                    continue
                for event in parser.parse(chunk):
                    if isinstance(event, MultipartSegment):
                        name = event.name or ""
                        if event.filename is None:
                            current = None
                            data.clear()
                        elif name != file_field or upload is not None:
                            raise HTTPException(400, f"Unexpected file in field {name!r}")
                        elif images_only and event.content_type not in IMAGE_TYPES:
                            raise HTTPException(415, "Unsupported image type")
                        else:
                            current = upload = GridFSWriter(
                                event.filename,
                                {"owner_id": user, "content_type": event.content_type},
                            )
                    elif event:
                        if current is not None:
                            await current.write(event)
                        elif len(data) + len(event) > MAX_FIELD_SIZE:
                            raise HTTPException(400, f"Field {name!r} is too large")
                        else:
                            data += event
                    elif current is not None:
                        await current.close()
                        current = None
                    else:
                        fields.setdefault(name, []).append(_decode(bytes(data)))
    except BaseException as exc:
        if upload is not None:
            await upload.abort()
        if isinstance(exc, MultipartError):
            raise HTTPException(400, "Invalid multipart data.") from exc
        raise
    return fields, upload


async def validate[M: BaseModel](
    model: type[M], fields: dict[str, list[str]], upload: GridFSWriter | None
) -> M:
    """Validate the fields like FastAPI does; delete the upload if they are invalid."""
    values: dict[str, Any] = {
        key: values if model.model_fields[key].annotation == list[str] else values[-1]
        for key, values in fields.items()
        if key in model.model_fields
    }
    try:
        return model.model_validate(values)
    except ValidationError as exc:
        if upload is not None:
            await upload.abort()
        raise RequestValidationError(exc.errors(include_url=False)) from None


class ProfileForm(BaseModel):
    display_name: Annotated[str, Field(max_length=100)]
    bio: Annotated[str, Field(max_length=2000)] = ""
    location: Annotated[str, Field(max_length=100)] = ""
    website: Annotated[str, Field(max_length=200)] = ""


class DocumentForm(BaseModel):
    title: Annotated[str, Field(max_length=200)]
    description: Annotated[str, Field(max_length=5000)] = ""
    tags: list[str] = []
    visibility: Annotated[str, Field(pattern="^(public|private)$")] = "private"


@router.put("/api/users/me/profile")
async def update_profile(request: Request, user: User) -> dict[str, Any]:
    fields, avatar = await parse(request, user, "avatar", images_only=True)
    form = await validate(ProfileForm, fields, avatar)
    update: dict[str, Any] = {**form.model_dump(), "updated_at": datetime.now(UTC)}
    if avatar is not None:
        update["avatar"] = {"file_id": avatar.id, "size": avatar.size}
    await db.users.update_one({"_id": user}, {"$set": update})
    return {"id": user, "avatar_size": avatar.size if avatar else None}


@router.post("/api/documents", status_code=201)
async def create_document(request: Request, user: User) -> dict[str, Any]:
    fields, file = await parse(request, user, "file")
    form = await validate(DocumentForm, fields, file)
    if file is None:
        raise RequestValidationError(
            [{"type": "missing", "loc": ("body", "file"), "msg": "Field required", "input": None}]
        )
    inserted = await db.documents.insert_one(
        {
            "owner_id": user,
            **form.model_dump(),
            "filename": file.filename,
            "content_type": file.metadata["content_type"],
            "file_id": file.id,
            "size": file.size,
            "sha256": file.digest.hexdigest(),
            "comment_count": 0,
            "created_at": datetime.now(UTC),
        }
    )
    return {"id": str(inserted.inserted_id), "size": file.size, "sha256": file.digest.hexdigest()}
