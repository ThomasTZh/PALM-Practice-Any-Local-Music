# Portable package verification

The portable assets are built from the committed source and the pinned Python/uv
manifest. A clean extraction was checked with the bundled interpreter:

- `bin/palm --help` completed successfully.
- the local server answered `/api/health` with `"status": "ok"`.
- the launcher wrote run state and `--stop` removed it.
- the bundled Sonic/Vamp analysis returned the expected chord, key, BPM and
  bar/beat results on the deterministic fixture.
- each release asset is listed in `SHA256SUMS`; the checksum is verified before
  publication.

The Windows installer, macOS app and Linux tar are separate release assets.
No model weights or inference environments are included in the source tree or
the portable packages.
