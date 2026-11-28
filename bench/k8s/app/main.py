"""A document-sharing API, written the way FastAPI applications usually are.

Every request is authenticated with a bearer token looked up in MongoDB. Files
are stored in GridFS, metadata in ordinary collections. The multipart parser
is chosen with the MULTIPART_PARSER environment variable: `python-multipart`
(Starlette's default) or `kirimi` (see kirimi_starlette.py). Nothing else
differs between the two.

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
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from gridfs import AsyncGridFSBucket
from pymongo import AsyncMongoClient, UpdateOne

PARSER = os.environ.get("MULTIPART_PARSER", "python-multipart")
if PARSER == "kirimi":
    from kirimi_starlette import install

    install()
elif PARSER != "python-multipart":
    raise SystemExit(f"Unknown MULTIPART_PARSER: {PARSER}")

MONGO_URL = os.environ.get("MONGO_URL", "mongodb://localhost:27017")
SEED_USERS = int(os.environ.get("SEED_USERS", "1000"))
SEED_DOCUMENTS = int(os.environ.get("SEED_DOCUMENTS", "1000"))
CHUNK_SIZE = 256 * 1024

client: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(MONGO_URL)
db = client.bench
bucket = AsyncGridFSBucket(db)


async def seed() -> None:
    """Create indexes, users, sessions and documents; idempotent."""
    await db.sessions.create_index("token", unique=True)
    await db.comments.create_index([("document_id", 1), ("created_at", -1)])
    now = datetime.now(UTC)
    await db.users.bulk_write(
        [
            UpdateOne(
                {"_id": f"user-{i}"},
                {"$setOnInsert": {"display_name": f"User {i}", "created_at": now}},
                upsert=True,
            )
            for i in range(SEED_USERS)
        ]
    )
    await db.sessions.bulk_write(
        [
            UpdateOne(
                {"token": f"token-{i}"},
                {"$setOnInsert": {"user_id": f"user-{i}", "created_at": now}},
                upsert=True,
            )
            for i in range(SEED_USERS)
        ]
    )
    await db.documents.bulk_write(
        [
            UpdateOne(
                {"_id": f"doc-{i}"},
                {
                    "$setOnInsert": {
                        "owner_id": f"user-{i % SEED_USERS}",
                        "title": f"Document {i}",
                        "description": "Seeded document",
                        "tags": ["seed", f"tag-{i % 17}"],
                        "visibility": "public",
                        "size": 0,
                        "comment_count": 0,
                        "seed": True,
                        "created_at": now,
                    }
                },
                upsert=True,
            )
            for i in range(SEED_DOCUMENTS)
        ]
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    await seed()
    yield
    await client.close()


app = FastAPI(lifespan=lifespan)


async def current_user(authorization: Annotated[str, Header()]) -> str:
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "Bearer token required")
    session = await db.sessions.find_one({"token": token}, {"user_id": 1})
    if session is None:
        raise HTTPException(401, "Invalid token")
    return session["user_id"]


User = Annotated[str, Depends(current_user)]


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


@app.put("/api/users/me/profile")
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


@app.post("/api/documents", status_code=201)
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
