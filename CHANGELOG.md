# Changelog

## 0.1.1 - 2026-09-07

- Audio verification fully decodes base64, parses uncompressed PCM WAV frames, validates completeness and measures sample energy. Silence, malformed headers and truncated frames no longer pass. Unsigned 8-bit and signed 16/24/32-bit PCM are supported; unsupported formats do not verify. (Review 13)
- File-write checks reject directories and other non-file output paths. (Review 14)

### Upgrade

Audio results now prove decodable, non-silent PCM data above the normalized RMS threshold of 0.0001. They do not prove that a person is singing or that a performance is good. File-write checks still use existence and recent modification time as limited evidence; they do not establish that the expected content was written. Unsupported audio formats must be decoded to supported PCM by the host before verification.

### Validation

54 tests pass, including `tests/test_review_regressions.py`; main README quickstart checked. Tests use synthetic data and isolated databases. No live provider calls or service actions were used.
