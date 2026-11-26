# Diskless upload foundation (integration pending)

This commit adds isolated, tested transport primitives, not a completed Feature 8.
No live upload routes, torrent engine or Android playback paths are switched over.

- streaming_upload.py: bounded ordered binary ingestion, backpressure, SHA-256 and acknowledgement callbacks.
- diskless_sources.py: bounded adapter for an already authorized HTTP response.
- torrent_rolling_buffer.py: rolling payload buffer and shared logical disk reservation, not a libtorrent storage backend.
- single_flight.py: event-loop-local coalescing of identical authorized operations.

Validation in isolated Python environment: 17 tests passed in the full local candidate.
A generated 10 GiB stream sent 1,024 mock parts with matching SHA-256, zero application payload write-open attempts and 41.44 MiB peak traced Python memory. A separate five-buffer benchmark measured 50 MiB peak allocated payload disk. These are mock-storage/component tests, not live Discord or libtorrent integration benchmarks.

Before activating: migrate browser/API/SDK/Android/HTTP/Drive/FTP routes, implement durable journal and orphan reconciliation, integrate and verify actual libtorrent piece storage, and validate Android playback and full application regression tests. Preserve the existing YouTube processing exception. Do not claim these features are deployed or fully implemented until those checks pass.

Base audit: 372932f70d63ebc1cfde7ac63975deb7a103474f.

Developer utilities now live under `scripts/`: run `python -m scripts.benchmarks.benchmark_diskless` for the synthetic benchmark and `python -m scripts.tools.apply_stream_integration .` for the source-guarded integration dry run. The integration tool only writes local changes when explicitly passed `--apply`.
