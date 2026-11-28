# End-to-end benchmark: FastAPI + MongoDB on Kubernetes

The microbenchmarks in [`multipart_bench`](../multipart_bench) measure the
parser alone, on bodies that are already in memory. This benchmark measures
what the parser changes for a whole service: a FastAPI application with
MongoDB, in a Kubernetes cluster, under load from clients that are far away
and upload slowly.

## Setup

```
                 loadgen node             app node                 db node
             ┌────────────────┐      ┌──────────────────┐      ┌───────────────┐
             │ k6 (open model)│      │ app-<variant> ×2 │      │ MongoDB 8.0   │
             │ fq: 20 Mbit/s  │─────▶│ FastAPI, uvicorn │─────▶│ (GridFS)      │
             │   per TCP flow │ 50 ms│ 1 CPU per pod    │ 1 ms │ 2 CPUs        │
             └────────────────┘  RTT └──────────────────┘  RTT └───────────────┘
```

- **Cluster:** [kind](https://kind.sigs.k8s.io/) with one node per component
  (`kind.yaml`). Each node is a container pinned to its own host CPUs (`run.py
  up --cpusets`), so the load generator and MongoDB do not take CPU time from
  the app. Traffic between nodes crosses a virtual network interface, as
  between machines.
- **App** (`app/`): a document-sharing API written the way FastAPI apps
  usually are, with `Form()` and `File()` parameters, a bearer token checked
  against MongoDB on every request, and uploads copied to GridFS with a
  SHA-256 of their content. Three Deployments of the same image, one per
  variant, each with 2 pods of 1 CPU (CFS limit, Guaranteed QoS) running one
  uvicorn process with uvloop and httptools.
  - `python-multipart`: Starlette's own parser.
  - `kirimi`: `app/kirimi_starlette.py` replaces Starlette's parser class with
    one built on `PushMultipartParser`. It produces the same `FormData`
    (verified on all generated bodies): `str` fields and `UploadFile`s in a
    `SpooledTemporaryFile` that rolls over to disk at 1 MB. Only the parser
    differs, not how the app handles uploads.
  - `kirimi-streaming`: like `kirimi`, but the two upload endpoints
    (`app/streaming.py`) read the body themselves with `PushMultipartParser`
    and write the file to GridFS while it arrives, 255 KB chunk by chunk, with
    no temporary file and no second pass over the data. The fields are
    validated with the same rules afterwards, and an upload with invalid
    fields is deleted again. pymongo's own GridFS writer buffers up to 32 MB
    before it writes, so the endpoints write the chunks themselves, in the
    standard GridFS format. Responses and stored files are the same as with
    the other variants. This shows what the app gains from a streaming
    design rather than from a faster parser alone.
- **MongoDB** (`manifests/mongo.yaml`): a single `mongod` with 2 CPUs and a
  1 GB WiredTiger cache, data on the node's disk. The database is reset before
  every measurement (uploads and comments deleted, seeded users, sessions and
  documents kept).
- **Load** (`loadgen/`): [k6](https://k6.io/) with a constant arrival rate.
  Requests keep arriving at the set rate even when the server falls behind,
  as with real users, so overload shows up as latency and errors rather than
  as a lower request rate. The request mix (`--mix`) defaults to:

  | Weight | Request | Body |
  |---:|---|---|
  | 40 | `GET /api/documents/{id}` | none |
  | 35 | `POST /api/comments` | 2–3 text fields, median 0.6 KB |
  | 15 | `PUT /api/users/me/profile` | 4 text fields, avatar in 70% (median 80 KB) |
  | 10 | `POST /api/documents` | 4–7 text fields and a file: median 400 KB, mean 0.9 MB, up to 9 MB |

  The bodies (`loadgen/make_bodies.py`) are built like browsers build them:
  Chrome and Firefox boundaries, non-ASCII text and filenames, random
  (incompressible) file contents. Sizes are log-normal.
- **Network:**
  - Clients have a 50 ms round-trip time (`--rtt`): `tc netem` on the load
    generator node's interface.
  - Each connection uploads at most 20 Mbit/s (`--uplink`), a typical home or
    mobile uplink: the `fq` qdisc paces every TCP flow of the k6 pod
    separately. Bodies therefore reach the app in small pieces spread over
    time, not in one burst, which is what the parser sees in production.
  - The app reaches MongoDB with a 1 ms round-trip time (`--db-rtt`), as
    across availability zones.

  There is no ingress or load balancer in front of the app; the load
  generator connects to the Service. A proxy that buffers request bodies
  (nginx does by default) would hand the app whole bodies quickly instead.
  Use `--uplink ''` to approximate that.

## Running

Requires Docker, kind and kubectl. The script uses only the Python standard
library.

```sh
python bench/k8s/run.py up       # create the cluster, build and deploy (a few minutes)
python bench/k8s/run.py bench    # about 11 minutes with the defaults
python bench/k8s/run.py down
```

`up` builds the app image from the working tree, so kirimi is built from
source. Run `up` again after changing the code. `bench --help` lists the
options: request rates, duration, rounds, mix and network parameters. Rates
and parsers alternate order between rounds, so drift (temperature, other
programs) affects both parsers alike. The defaults for `--cpusets` suit a
16-thread Intel 12th gen CPU; adjust them for other machines, or pass `''`.

Results go to `results/<timestamp>/`: `report.md`, `results.json` (all k6
metrics and CPU counters per run) and `setup.json`.

## What is measured

- **App CPU per request:** CPU time of the app containers (cgroup
  `cpu.stat`) during a run, divided by the number of requests. This is the
  cost of the parser in the context of everything else the app does
  (validation, MongoDB driver, GridFS, hashing), and does not depend on how
  busy the machine is.
- **Latency** per request type, as clients see it, including the time to
  upload the body. For uploads most of this is the network; the parser can
  only shorten the part that the app spends on CPU.
- **Saturation:** with 2 CPUs, the app stops keeping up at some rate. Beyond
  it, latency grows without bound, CFS throttling rises, and k6 drops
  requests (more than its maximum of concurrent requests are waiting). The
  parser that needs less CPU per request saturates later.

Each run starts with a short probe that opens a new connection for every
request; its TCP connect time is the client round-trip time, which the report
shows next to the configured one.

## Limitations

- Everything runs on one machine. CPU pinning separates the components, but
  they share caches, memory bandwidth and the disk.
- k6 does not do TLS here. TLS is usually terminated before the app, so it
  would not change the app's CPU time.
- Turbo boost and frequency scaling are left on, as on most servers. Use
  `--rounds` to see the variation between runs.
