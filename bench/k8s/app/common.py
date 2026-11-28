"""Shared by the app variants: the MongoDB client, seeding and authentication."""

import os
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import Depends, Header, HTTPException
from gridfs import AsyncGridFSBucket
from pymongo import AsyncMongoClient, UpdateOne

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


async def current_user(authorization: Annotated[str, Header()]) -> str:
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "Bearer token required")
    session = await db.sessions.find_one({"token": token}, {"user_id": 1})
    if session is None:
        raise HTTPException(401, "Invalid token")
    return session["user_id"]


User = Annotated[str, Depends(current_user)]
