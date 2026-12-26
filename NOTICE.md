# NOTICE - FLEXPART-GPU

## Project origin

`flexpart-gpu` is a standalone Rust/WebGPU reimplementation of FLEXPART components.
The scientific concepts, physical schemes, and part of the algorithmic structures
originate from the upstream FLEXPART project.

This repository is an independent and unofficial effort and is not affiliated with,
or endorsed by, the official FLEXPART development team. FLEXPART 11.2 is used as a
reference oracle for explicitly scoped compatibility and validation work; this does
not imply that the project as a whole has achieved scientific parity with upstream.

## Upstream reference

- Original project: FLEXPART
- Official home page: <https://www.flexpart.eu/>
- Upstream v11 repository: <https://gitlab.phaidra.org/flexpart/flexpart>
- Upstream license: `GPL-3.0-or-later`

## Third-party code

`src/meteorology/vertical/pinned_logf.rs` is a Rust port of the binary32 logarithm
in ARM optimized-routines v24.05 (`math/logf.c`, `math/logf_data.c`,
<https://github.com/ARM-software/optimized-routines>). The upstream license is
`MIT OR Apache-2.0 WITH LLVM-exception`; this project uses it under the MIT terms:

> MIT License
>
> Copyright (c) 2017-2023, Arm Limited.
>
> Permission is hereby granted, free of charge, to any person obtaining a copy
> of this software and associated documentation files (the "Software"), to deal
> in the Software without restriction, including without limitation the rights
> to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
> copies of the Software, and to permit persons to whom the Software is
> furnished to do so, subject to the following conditions:
>
> The above copyright notice and this permission notice shall be included in all
> copies or substantial portions of the Software.
>
> THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
> IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
> FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
> AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
> LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
> OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
> SOFTWARE.

`vendor/eccodes` is the Rust crate `eccodes` 0.14.0 by Jakub Lewandowski
(<https://github.com/ScaleWeather/eccodes>) under the
[Apache License 2.0](vendor/eccodes/LICENSE), with changes for native Windows.
Each changed file says so in its first line; [vendor/README.md](vendor/README.md)
records the source and the changes.

## Distribution rules

For publication or distribution of this project:

1. Keep the work under terms compatible with the applicable GPL obligations.
2. Preserve upstream copyright, attribution, and license notices.
3. Clearly identify modifications and additions made by this project.
4. Provide corresponding source code when required by the GPL.
5. Do not present this project as inheriting or replacing FLEXPART's historical
   scientific validation without explicit evidence for the claimed scope.

## Note on AI-assisted development

The use of AI tools to assist with translation, porting, implementation, review, or
documentation does not change the licensing or attribution obligations applicable to
the resulting work.

## Project maintainer

Andre Schmitz  
Email: `andre_schmitz@web.de`
