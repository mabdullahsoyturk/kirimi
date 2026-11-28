"""Generate the multipart request bodies that the load generator sends.

    python make_bodies.py OUTDIR

The bodies look like the ones browsers send for `fetch(url, {body: formData})`:
Chrome and Firefox boundaries, fields in form order, files with a filename and
a Content-Type. File contents are random bytes, like compressed images and
PDFs. Sizes follow log-normal distributions, sampled at evenly spaced
quantiles, so a few dozen bodies per request type cover the distribution
without randomness between runs. Everything is deterministic.

Request types (see also the app in ../app/main.py):

- comment:  document_id, body (text), rating
- profile:  display_name, bio, location, website, and in 70% an avatar
            (JPEG/PNG/WebP, median 80 KB)
- document: title, description, 1-4 tags, file (median 400 KB, mean ~1 MB,
            up to 25 MB), visibility
"""

import json
import math
import random
import string
import sys
from pathlib import Path
from statistics import NormalDist

SEED_USERS = 1000
SEED_DOCUMENTS = 1000

WORDS = (
    "the quality of this report is great and the figures on page three explain the results "
    "well but I would like to see more data about costs revenue forecast quarterly review "
    "team meeting notes draft final version approved pending update thanks for sharing "
    "café naïve façade über straße größe çok güzel teşekkürler 日本語 データ 报告 ✓ 👍"
).split()


def lognormal_quantiles(n: int, median: float, sigma: float, lo: float, hi: float) -> list[int]:
    """n sizes at evenly spaced quantiles of a log-normal distribution."""
    normal = NormalDist()
    mu = math.log(median)
    return [
        int(min(hi, max(lo, math.exp(mu + sigma * normal.inv_cdf((i + 0.5) / n)))))
        for i in range(n)
    ]


def text(rng: random.Random, length: int) -> str:
    out: list[str] = []
    size = 0
    while size < length:
        word = rng.choice(WORDS)
        out.append(word)
        size += len(word) + 1
    sentence = " ".join(out)
    return sentence[0].upper() + sentence[1:] + "."


def boundary(rng: random.Random) -> str:
    if rng.random() < 0.7:  # Chrome, Edge, Safari
        alphabet = string.ascii_letters + string.digits
        return "----WebKitFormBoundary" + "".join(rng.choices(alphabet, k=16))
    return "----geckoformboundary" + "".join(rng.choices("0123456789abcdef", k=32))  # Firefox


Part = tuple[str, str | bytes, str | None, str | None]  # name, value, filename, content type


def encode(parts: list[Part], bnd: str) -> bytes:
    out = bytearray()
    for name, value, filename, ctype in parts:
        out += f"--{bnd}\r\n".encode()
        disposition = f'form-data; name="{name}"'
        if filename is not None:
            disposition += f'; filename="{filename}"'
        out += f"Content-Disposition: {disposition}\r\n".encode()
        if ctype is not None:
            out += f"Content-Type: {ctype}\r\n".encode()
        out += b"\r\n"
        out += value.encode() if isinstance(value, str) else value
        out += b"\r\n"
    out += f"--{bnd}--\r\n".encode()
    return bytes(out)


def comments(rng: random.Random, n: int) -> list[list[Part]]:
    lengths = lognormal_quantiles(n, 300, 0.9, 10, 9000)
    rng.shuffle(lengths)
    bodies = []
    for length in lengths:
        parts: list[Part] = [
            ("document_id", f"doc-{rng.randrange(SEED_DOCUMENTS)}", None, None),
            ("body", text(rng, length), None, None),
        ]
        if rng.random() < 0.5:
            parts.append(("rating", str(rng.randint(1, 5)), None, None))
        bodies.append(parts)
    return bodies


IMAGE_TYPES = [("image/jpeg", "jpg", 0.7), ("image/png", "png", 0.2), ("image/webp", "webp", 0.1)]


def profiles(rng: random.Random, n: int) -> list[list[Part]]:
    with_avatar = round(n * 0.7)
    sizes = lognormal_quantiles(with_avatar, 80_000, 0.7, 8_000, 2_000_000)
    rng.shuffle(sizes)
    bodies = []
    for i in range(n):
        parts: list[Part] = [
            ("display_name", text(rng, rng.randint(5, 30))[:100], None, None),
            ("bio", text(rng, rng.randint(0, 600))[:2000], None, None),
            ("location", rng.choice(["Berlin", "İstanbul", "東京", "São Paulo", ""]), None, None),
            ("website", f"https://example.com/~{rng.randrange(10_000)}", None, None),
        ]
        if i < with_avatar:
            ctype, ext = rng.choices(
                [(t, e) for t, e, _ in IMAGE_TYPES], [w for _, _, w in IMAGE_TYPES]
            )[0]
            parts.append(
                ("avatar", rng.randbytes(sizes[i]), f"IMG_{rng.randrange(10_000):04}.{ext}", ctype)
            )
        bodies.append(parts)
    rng.shuffle(bodies)
    return bodies


FILE_TYPES = [
    ("application/pdf", "pdf", 0.5),
    ("image/jpeg", "jpg", 0.2),
    ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx", 0.15),
    ("application/zip", "zip", 0.1),
    ("video/mp4", "mp4", 0.05),
]


def documents(rng: random.Random, n: int) -> list[list[Part]]:
    sizes = lognormal_quantiles(n, 400_000, 1.3, 16_000, 25_000_000)
    rng.shuffle(sizes)
    bodies = []
    for size in sizes:
        ctype, ext = rng.choices([(t, e) for t, e, _ in FILE_TYPES], [w for _, _, w in FILE_TYPES])[
            0
        ]
        parts: list[Part] = [
            ("title", text(rng, rng.randint(10, 80))[:200], None, None),
            ("description", text(rng, rng.randint(0, 1500))[:5000], None, None),
        ]
        for _ in range(rng.randint(1, 4)):
            parts.append(
                ("tags", rng.choice(["finance", "q3", "draft", "legal", "hr", "ops"]), None, None)
            )
        parts.append(
            ("file", rng.randbytes(size), f"{text(rng, 12)[:-1].replace(' ', '_')}.{ext}", ctype)
        )
        parts.append(("visibility", rng.choice(["public", "private"]), None, None))
        bodies.append(parts)
    return bodies


KINDS = {
    # kind: (method, path, generator, number of bodies)
    "comment": ("POST", "/api/comments", comments, 64),
    "profile": ("PUT", "/api/users/me/profile", profiles, 48),
    "document": ("POST", "/api/documents", documents, 64),
}


def main(outdir: Path) -> None:
    outdir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(20261128)
    manifest: dict[str, object] = {"users": SEED_USERS, "documents": SEED_DOCUMENTS}
    for kind, (method, path, generate, n) in KINDS.items():
        entries = []
        sizes = []
        for i, parts in enumerate(generate(rng, n)):
            bnd = boundary(rng)
            body = encode(parts, bnd)
            name = f"{kind}-{i:03}.bin"
            (outdir / name).write_bytes(body)
            sizes.append(len(body))
            entries.append(
                {
                    "file": name,
                    "method": method,
                    "path": path,
                    "content_type": f"multipart/form-data; boundary={bnd}",
                    "size": len(body),
                }
            )
        sizes.sort()
        print(
            f"{kind:<9} {n:3} bodies, median {sizes[n // 2] / 1e3:8.1f} KB, "
            f"mean {sum(sizes) / n / 1e3:8.1f} KB, max {sizes[-1] / 1e3:8.1f} KB"
        )
        manifest[kind] = entries
    (outdir / "manifest.json").write_text(json.dumps(manifest, indent=1))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
