"""A document-sharing API, written the way FastAPI applications usually are.

Every request is authenticated with a bearer token looked up in MongoDB. Files
are stored in GridFS, metadata in ordinary collections. The MULTIPART_PARSER
environment variable selects the variant:

- `python-multipart`: Starlette's default parser.
- `kirimi`: kirimi in place of Starlette's parser (kirimi_starlette.py);
  nothing else differs.
- `kirimi-streaming`: like `kirimi`, but the two upload endpoints parse the
  body themselves as it arrives and write files to GridFS while the client
  is still sending (streaming.py), instead of receiving `UploadFile`s that
  were spooled to memory or disk first.

Endpoints:

- GET  /api/documents/{id}        read a document's metadata
- POST /api/comments              small form: comment on a document
- PUT  /api/users/me/profile      form with an avatar image
- POST /api/documents             form with a document upload
"""

import hashlib
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Any

from bson import ObjectId
from common import CHUNK_SIZE, User, bucket, client, db, seed
from fastapi import FastAPI, File, Form, HTTPException, UploadFile

PARSER = os.environ.get("MULTIPART_PARSER", "python-multipart")
if PARSER in ("kirimi", "kirimi-streaming"):
    from kirimi_starlette import install

    install()
elif PARSER != "python-multipart":
    raise SystemExit(f"Unknown MULTIPART_PARSER: {PARSER}")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    await seed()
    yield
    await client.close()


app = FastAPI(lifespan=lifespan)


async def store(upload: UploadFile, owner_id: str) -> tuple[ObjectId, int, str]:
    """Copy an upload to GridFS; return its id, size and SHA-256."""
    digest = hashlib.sha256()
    size = 0
    async with bucket.open_upload_stream(
        upload.filename or "upload",
        metadata={"owner_id": owner_id, "content_type": upload.content_type},
    ) as grid_in:
        while chunk := await upload.read(CHUNK_SIZE):
            digest.update(chunk)
            size += len(chunk)
            await grid_in.write(chunk)
    await upload.close()
    return grid_in._id, size, digest.hexdigest()


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok", "parser": PARSER}


@app.get("/api/documents/{document_id}")
async def get_document(document_id: str, user: User) -> dict[str, Any]:
    doc = await db.documents.find_one({"_id": document_id})
    if doc is None:
        raise HTTPException(404, "No such document")
    if doc["visibility"] != "public" and doc["owner_id"] != user:
        raise HTTPException(403, "Not allowed")
    doc["id"] = str(doc.pop("_id"))
    doc.pop("file_id", None)
    return doc


@app.post("/api/comments", status_code=201)
async def create_comment(
    user: User,
    document_id: Annotated[str, Form()],
    body: Annotated[str, Form(max_length=10_000)],
    rating: Annotated[int | None, Form(ge=1, le=5)] = None,
) -> dict[str, str]:
    result = await db.documents.update_one({"_id": document_id}, {"$inc": {"comment_count": 1}})
    if not result.matched_count:
        raise HTTPException(404, "No such document")
    inserted = await db.comments.insert_one(
        {
            "document_id": document_id,
            "author_id": user,
            "body": body,
            "rating": rating,
            "created_at": datetime.now(UTC),
        }
    )
    return {"id": str(inserted.inserted_id)}


async def update_profile(
    user: User,
    display_name: Annotated[str, Form(max_length=100)],
    bio: Annotated[str, Form(max_length=2000)] = "",
    location: Annotated[str, Form(max_length=100)] = "",
    website: Annotated[str, Form(max_length=200)] = "",
    avatar: Annotated[UploadFile | None, File()] = None,
) -> dict[str, Any]:
    update: dict[str, Any] = {
        "display_name": display_name,
        "bio": bio,
        "location": location,
        "website": website,
        "updated_at": datetime.now(UTC),
    }
    if avatar is not None:
        if avatar.content_type not in ("image/jpeg", "image/png", "image/webp"):
            raise HTTPException(415, "Unsupported image type")
        file_id, size, _ = await store(avatar, user)
        update["avatar"] = {"file_id": file_id, "size": size}
    await db.users.update_one({"_id": user}, {"$set": update})
    return {"id": user, "avatar_size": update.get("avatar", {}).get("size")}


async def create_document(
    user: User,
    title: Annotated[str, Form(max_length=200)],
    file: Annotated[UploadFile, File()],
    description: Annotated[str, Form(max_length=5000)] = "",
    tags: Annotated[list[str], Form()] = [],  # noqa: B006
    visibility: Annotated[str, Form(pattern="^(public|private)$")] = "private",
) -> dict[str, Any]:
    file_id, size, sha256 = await store(file, user)
    inserted = await db.documents.insert_one(
        {
            "owner_id": user,
            "title": title,
            "description": description,
            "tags": tags,
            "visibility": visibility,
            "filename": file.filename,
            "content_type": file.content_type,
            "file_id": file_id,
            "size": size,
            "sha256": sha256,
            "comment_count": 0,
            "created_at": datetime.now(UTC),
        }
    )
    return {"id": str(inserted.inserted_id), "size": size, "sha256": sha256}


if PARSER == "kirimi-streaming":
    from streaming import router

    app.include_router(router)
else:
    app.put("/api/users/me/profile")(update_profile)
    app.post("/api/documents", status_code=201)(create_document)
