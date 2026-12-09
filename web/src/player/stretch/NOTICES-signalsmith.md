# Third-party notices: Signalsmith stretch and WebAssembly toolchain

The compiled WebAssembly artifacts in `dist/` (`stretch-scalar.{js,wasm}` and
`stretch-simd.{js,wasm}`) are built from the following MIT-licensed upstream
libraries together with PALM's original `stretch_wrapper.cpp` using Emscripten
4.0.23 (exact commits and SHA-256 digests are recorded in `BUILD.md`).

## signalsmith-stretch

Upstream: https://github.com/Signalsmith-Audio/signalsmith-stretch
Pinned commit: `a670068d9aeb64913331d5cc29337b19a457a7df` (cloned locally into
gitignored `third_party/signalsmith-stretch` when rebuilding).

```text
MIT License

Copyright (c) 2022 Geraint Luff / Signalsmith Audio Ltd.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## signalsmith-linear

Upstream: https://github.com/Signalsmith-Audio/linear
Pinned tag: `0.6.4` (`de55e6a50ffcf6f8f43f649692d94691c7025151`, cloned locally
into gitignored `third_party/signalsmith-linear` when rebuilding).

```text
MIT License

Copyright (c) 2025 Signalsmith Audio

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Emscripten toolchain runtime (musl and compiler-rt)

The compiled modules in `dist/` were produced with Emscripten 4.0.23
(https://emscripten.org/, MIT and University of Illinois/NCSA licences) and may
embed unmodified runtime portions of:

- Emscripten runtime glue: Copyright (c) 2018 Emscripten authors, MIT / NCSA
  (https://github.com/emscripten-core/emscripten/blob/4.0.23/LICENSE).
- musl libc: Copyright (c) 2005-2020 Rich Felker, et al., MIT
  (https://git.musl-libc.org/cgit/musl/tree/COPYRIGHT).
- LLVM compiler-rt: Apache-2.0 WITH LLVM-exception
  (https://github.com/llvm/llvm-project/blob/main/compiler-rt/LICENSE.TXT).

Full MIT and Apache-2.0 licence texts are stored in
`licenses/third_party/licenses/MIT.txt` and
`licenses/third_party/licenses/Apache-2.0.txt`.
