# kirimi

A fast, streaming `multipart/form-data` parser for Python, written in Rust.
The name is Japanese for a slice cut from a whole fish (切り身), which is what
it does to request bodies.

kirimi is a drop-in replacement for
[multipart](https://github.com/defnull/multipart): it provides the same public
API with the same signatures and semantics, and is faster on every input,
including adversarial ones.

- **Fast:** faster than `multipart` in every benchmark scenario, up to 7.6×; see
  [Performance](#performance).
- **Streaming:** a sans-IO push parser, plus blocking, async and WSGI helpers.
- **Robust:** worst-case linear time, fuzzed, and tested against `multipart`
  with property-based differential tests.
- **Modern:** Python 3.12+, including free-threaded builds; fully typed.

## Installation

```sh
pip install kirimi-multipart
```

The package is imported as `kirimi`.

Wheels are available for CPython 3.12–3.15 (including free-threaded 3.14t and
3.15t) on Linux (glibc and musl), macOS and Windows, on x86-64 and ARM64.

## Usage

Parse a WSGI request into form fields and file uploads:

```python
from kirimi import parse_form_data

forms, files = parse_form_data(environ)
name = forms.get("name")                # str
upload = files.get("upload")            # MultipartPart
if upload is not None:
    upload.save_as("/srv/uploads/upload.bin")
```

Parse a stream part by part. Small parts stay in memory, large ones are spooled
to temporary files:

```python
from kirimi import MultipartParser

for part in MultipartParser(stream, boundary, content_length):
    print(part.name, part.filename, part.size, part.is_buffered())
```

Or drive the non-blocking parser yourself, for example in an async server:

```python
from kirimi import MultipartSegment, PushMultipartParser

with PushMultipartParser(boundary) as parser:
    while not parser.closed:
        for event in parser.parse(read(65536)):
            if isinstance(event, MultipartSegment):
                ...  # start of a part: event.name, event.filename, event.headerlist
            elif event:
                ...  # chunk of the part body (bytes)
            else:
                ...  # end of the part
```

`PushMultipartParser.parse_blocking()` and `parse_async()` wrap this loop for
blocking and async `read` functions. See the
[multipart documentation](https://multipart.readthedocs.io/) for the full API.

Runnable servers for each of these, with limits and error handling, are in
[examples](https://github.com/mabdullahsoyturk/kirimi/tree/master/examples):

- [`wsgi_app.py`](https://github.com/mabdullahsoyturk/kirimi/blob/master/examples/wsgi_app.py):
  `parse_form_data` in a WSGI application that saves the uploads.
- [`streaming.py`](https://github.com/mabdullahsoyturk/kirimi/blob/master/examples/streaming.py):
  `MultipartParser` reading part by part from an `http.server` socket.
- [`non_blocking.py`](https://github.com/mabdullahsoyturk/kirimi/blob/master/examples/non_blocking.py):
  `PushMultipartParser` in an asyncio server that hashes uploads as they
  arrive, without buffering.

## Performance

Throughput relative to `multipart` 2.0.1 in
[multipart_bench](https://github.com/defnull/multipart_bench) (higher is
better):

| Scenario | Description | Non-blocking | Blocking |
|---|---|---:|---:|
| simple | Two small text fields | 4.98× | 7.61× |
| large | 100 small text fields | 5.82× | 6.92× |
| upload | One 32 MB file | 3.49× | 1.27× |
| mixed | Text fields and two files (1 MB, 2 MB) | 3.49× | 1.46× |
| worstcase_crlf | 1 MB of `\r\n` | 3.09× | 1.61× |
| worstcase_lf | 1 MB of `\n` | 3.51× | 1.47× |
| worstcase_bchar | 1 MB of near-boundaries | 3.01× | 1.61× |
| worstcase_junk | 1 MB of junk around the form | 4.89× | 5.26× |

The blocking results for large files are bounded by writes to temporary files.
Absolute numbers, the other parsers and the test setup are in
[bench/RESULTS.md](https://github.com/mabdullahsoyturk/kirimi/blob/master/bench/RESULTS.md).

## Differences from `multipart`

These make the result independent of how the input is split into chunks:

- A bare LF in a part header line is always an error. `multipart` accepts it if
  a CRLF follows in the same chunk.
- A first boundary that does not follow a CRLF is always an error. `multipart`
  misses the byte in front of it if the boundary straddles two chunks.
- A header line of exactly `max_header_size` bytes is accepted. `multipart`
  rejects it if a chunk ends between its CR and LF.
- `MultipartParser` counts a part that is spooled to disk towards
  `memory_limit` with the `spool_limit` bytes it held in memory first.
  `multipart` does not count them if a single chunk takes the part past the
  spool limit.

Other differences:

- Boundaries containing CR are rejected (RFC 2046 does not allow them).
- `header_charset` supports UTF-8, Latin-1 and ASCII only.
- Non-ASCII header names are rejected.
- `parse()` returns a list of events instead of a generator, and raises errors
  before returning any events of the failing chunk.
- `MultipartParser` and `MultipartPart` are implemented in Rust. They have the
  same public attributes and methods and can be subclassed, but lack the
  private ones (`_segment`, `_done`, `_part_iter`, `_iterparse`). An unlimited
  `MultipartPart.memfile_limit` reads back as the largest 64-bit integer
  instead of `inf`.

## Contributing

See [CONTRIBUTING.md](https://github.com/mabdullahsoyturk/kirimi/blob/master/CONTRIBUTING.md) for the development setup, project
layout and design notes.

## License

MIT
