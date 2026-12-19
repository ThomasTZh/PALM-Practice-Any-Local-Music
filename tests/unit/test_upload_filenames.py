"""Upload filename decoding tests (literal %, APFS NFD -> NFC, RFC 5987)."""

from __future__ import annotations

import unicodedata

from basseparate.api.import_routes import decode_upload_text
from basseparate.api.uploads import decode_rfc5987_value


def test_decode_upload_text_preserves_literal_percent_signs() -> None:
    assert decode_upload_text("100% Pure Love.mp3") == "100% Pure Love.mp3"
    assert decode_upload_text("Track %20 Demo.wav") == "Track %20 Demo.wav"
    assert decode_upload_text("50%AB Mix.wav") == "50%AB Mix.wav"
    assert decode_upload_text("caf%C3%A9%20demo.wav") == "café demo.wav"
    assert decode_upload_text(None) is None


def test_decode_upload_text_recovers_utf8_and_normalizes_apfs_nfd_to_nfc() -> None:
    nfd = unicodedata.normalize("NFD", "Café 100% — Résumé.wav")
    # Simulate HTTP header bytes decoded as Latin-1.
    latin1_mangled = nfd.encode("utf-8").decode("latin-1")
    result = decode_upload_text(latin1_mangled)
    assert result == unicodedata.normalize("NFC", "Café 100% — Résumé.wav")
    assert result is not None and unicodedata.is_normalized("NFC", result)


def test_decode_rfc5987_value_decodes_percent_encoded_utf8() -> None:
    assert decode_rfc5987_value("UTF-8''100%25%20Caf%C3%A9.mp3") == "100% Café.mp3"
    assert decode_rfc5987_value("utf-8'en'Track%20%2520%20Demo.wav") == "Track %20 Demo.wav"


def test_header_parameter_preserves_semicolons_and_escaped_quotes_in_filenames(
    tmp_path: object,
) -> None:
    """Regression for F10: legal macOS filenames with ';' must not truncate or lose suffix."""
    import asyncio
    from pathlib import Path

    from basseparate.api.uploads import header_parameter, parse_multipart_upload

    disposition = 'form-data; name="file"; filename="Bach; Cello Suite No. 1.flac"'
    assert header_parameter(disposition, "name") == "file"
    assert header_parameter(disposition, "filename") == "Bach; Cello Suite No. 1.flac"

    escaped = 'form-data; name="file"; filename="Take \\"A\\"; Part 2.wav"'
    assert header_parameter(escaped, "filename") == 'Take "A"; Part 2.wav'

    boundary = "----PalmTestBoundary"
    body = (
        f"--{boundary}\r\n"
        f"Content-Disposition: {disposition}\r\n"
        "Content-Type: audio/flac\r\n"
        "\r\n"
        "fLaC-payload\r\n"
        f"--{boundary}--\r\n"
    ).encode()

    class FakeRequest:
        headers = {"content-type": f"multipart/form-data; boundary={boundary}"}

        async def stream(self):
            yield body

    parsed = asyncio.run(
        parse_multipart_upload(
            FakeRequest(),  # type: ignore[arg-type]
            target_dir=Path(str(tmp_path)),
            max_bytes=1024,
        )
    )
    uploaded = parsed.files["file"]
    assert uploaded.filename == "Bach; Cello Suite No. 1.flac"
    assert uploaded.path.suffix == ".flac"
    assert uploaded.path.read_bytes() == b"fLaC-payload"


def test_import_upload_runs_import_source_off_event_loop(
    tmp_path: object, monkeypatch: object
) -> None:
    """Regression for M6: synchronous import_source runs via asyncio.to_thread."""
    import asyncio
    import threading
    from pathlib import Path
    from types import SimpleNamespace

    from basseparate.api import import_routes
    from basseparate.config import DataPaths, Settings

    root = Path(str(tmp_path))
    settings = Settings(data_dir=root / "data")
    paths = DataPaths.from_root(root / "data").ensure()
    uploaded = root / "sample.wav"
    uploaded.write_bytes(b"RIFF")

    loop_tid = threading.get_ident()
    worker_tids: list[int] = []

    async def fake_parse(*_args: object, **_kwargs: object) -> object:
        return SimpleNamespace(
            files={"file": SimpleNamespace(path=uploaded, filename="sample.wav")},
            fields={},
        )

    def fake_import_source(**_kwargs: object) -> object:
        worker_tids.append(threading.get_ident())
        return SimpleNamespace(id="p1")

    monkeypatch.setattr(import_routes, "parse_multipart_upload", fake_parse)  # type: ignore[attr-defined]
    monkeypatch.setattr(import_routes, "import_source", fake_import_source)  # type: ignore[attr-defined]
    monkeypatch.setattr(import_routes, "library_entry", lambda p: {"id": p.id})  # type: ignore[attr-defined]
    monkeypatch.setattr(import_routes, "project_response", lambda p: {"id": p.id})  # type: ignore[attr-defined]

    async def run() -> dict[str, object]:
        nonlocal loop_tid
        loop_tid = threading.get_ident()
        return await import_routes._import_upload(
            object(),  # type: ignore[arg-type]
            settings=settings,
            paths=paths,
            store=object(),  # type: ignore[arg-type]
            name=None,
            sample_rate=None,
        )

    payload = asyncio.run(run())
    assert payload == {"entry": {"id": "p1"}, "project": {"id": "p1"}}
    assert len(worker_tids) == 1
    assert worker_tids[0] != loop_tid
