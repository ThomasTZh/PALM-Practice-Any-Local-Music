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
