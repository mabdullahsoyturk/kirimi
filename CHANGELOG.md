# Changelog

All notable changes to kirimi are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project
follows [Semantic Versioning](https://semver.org/).

Entries are generated from the fragments in `changelog.d/` with
[towncrier](https://towncrier.readthedocs.io/); see
[CONTRIBUTING.md](CONTRIBUTING.md#changelog).

<!-- towncrier release notes start -->

## [0.2.0](https://github.com/mabdullahsoyturk/kirimi/releases/tag/v0.2.0) - 2026-11-28

### Changed

- `MultipartParser` writes parts that exceed the spool limit to the temporary file's descriptor directly on POSIX, without holding the GIL, instead of through the Python file object. This makes spooled uploads up to 10% faster.

### Fixed

- `MultipartParser` raises "Memory limit reached" regardless of how the input is split: a part that is spooled to disk now counts towards `memory_limit` with the `spool_limit` bytes it held in memory first, even if a single chunk takes it past the spool limit.


## [0.1.0](https://github.com/mabdullahsoyturk/kirimi/releases/tag/v0.1.0) - 2026-10-26

### Added

- First release: a drop-in replacement for [multipart](https://github.com/defnull/multipart) 2.0 with a Rust core. It provides `PushMultipartParser`, `MultipartParser`, `parse_form_data` and the header helpers with the same API, and wheels for CPython 3.12–3.15, including free-threaded builds.
