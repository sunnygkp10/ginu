# Third-party notices

Ginu is licensed under the Apache License 2.0 (see `LICENSE` and `NOTICE`). It bundles a small number of
third-party binaries and libraries inside the Mac app and the Windows ARM64 runtime. This file records
what those are, under what licence, and how each one was checked — the
same discipline `build/licence-exceptions.toml` holds Python dependencies
to, extended to native code that never appears in a `pip`/`uv` manifest.

**No GPL- or AGPL-licensed code is bundled anywhere in Ginu, and none is
installed by a source checkout.** Every native entry below is permissive
(ISC, BSD, or MIT/X11-style). One entry, NVIDIA cuBLAS, is not bundled: it
is fetched on demand on Linux x64 under NVIDIA's EULA. The package
dependencies of every part of the repository (Python, JavaScript, Rust,
Android, iOS) are summarised in
[Dependency licence audit](#dependency-licence-audit) at the end of this
file, including the two LGPL Python packages the runtime does carry.

## tmux — bundled on macOS (`Contents/Resources/bin/tmux`)

The Shell area in vori runs on tmux (`vori/shell/tmux.py`). A clean Mac
with no tmux on `PATH` used to fail the Prerequisites screen for it; vori
now ships its own copy so that check passes without asking anyone to
`brew install` anything first (macprereq, 2026-09-27). vori only ever
prefers this copy when the system has no tmux of its own —
`vori/shell/tmux.py`'s `_select_binary()`.

Built by `scripts/build_tmux.py`, from pinned, sha256-verified source, and
re-signed with the release's own Developer ID by `scripts/release.py`'s
`step_sign` (every Mach-O in the bundle is signed there; this binary is
not special-cased).

| Component | Version | Licence | Statically linked? |
|---|---|---|---|
| [tmux](https://github.com/tmux/tmux) | 3.4 | ISC | — (this is the shipped binary) |
| [libevent](https://libevent.org/) | Homebrew `libevent` at build time | BSD 3-Clause | Yes (`libevent.a`) |
| [utf8proc](https://github.com/JuliaStrings/utf8proc) | 2.9.0 | MIT + a permissive Unicode-data notice | Yes (built from source; Homebrew's own package ships no static archive) |
| [ncurses](https://invisible-island.net/ncurses/) | macOS's own `/usr/lib/libncurses.5.4.dylib` | MIT/X11-style | No — dynamically linked against the operating system's own copy, present on every Mac; nothing of ncurses' is bundled by vori. `scripts/build_tmux.py`'s docstring records how this was measured, since tmux's own build system does not document it. |

Full licence texts:

### tmux — ISC

```
Permission to use, copy, modify, and distribute this software for any
purpose with or without fee is hereby granted, provided that the above
copyright notice and this permission notice appear in all copies.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES
WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR
ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
WHATSOEVER RESULTING FROM LOSS OF MIND, USE, DATA OR PROFITS, WHETHER
IN AN ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING
OUT OF OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
```

(Verified from the `COPYING` file in the tmux 3.4 release tarball,
2026-09-27 — most individual source files carry this same ISC text at
their head; the README/CHANGES/FAQ/TODO files use it too.)

### libevent — BSD 3-Clause

```
Copyright (c) 2000-2007 Niels Provos <provos@citi.umich.edu>
Copyright (c) 2007-2012 Niels Provos and Nick Mathewson

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions
are met:
1. Redistributions of source code must retain the above copyright
   notice, this list of conditions and the following disclaimer.
2. Redistributions in binary form must reproduce the above copyright
   notice, this list of conditions and the following disclaimer in the
   documentation and/or other materials provided with the distribution.
3. The name of the author may not be used to endorse or promote products
   derived from this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE AUTHOR ``AS IS'' AND ANY EXPRESS OR
IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES
OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED.
IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR ANY DIRECT, INDIRECT,
INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT
NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF
THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

(Verified from Homebrew's installed `libevent` package licence file,
2026-09-27. Portions of libevent carry per-file BSD notices for other
contributors; the terms are the same three-clause licence.)

### utf8proc — MIT (plus a permissive Unicode data notice)

```
Copyright (c) 2014-2021 by Steven G. Johnson, Jiahao Chen, Tony Kelman,
Jonas Fonseca, and other contributors listed in the git history.

Permission is hereby granted, free of charge, to any person obtaining a
copy of this software and associated documentation files (the "Software"),
to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense,
and/or sell copies of the Software, and to permit persons to whom the
Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER
DEALINGS IN THE SOFTWARE.
```

The original Public Software Group utf8proc licence (also MIT) and the
Unicode data-file permission notice that `utf8proc_data.c` derives from
are reproduced in full in the `LICENSE.md` of the utf8proc 2.9.0 release
tarball this build pins (`scripts/build_tmux.py`'s `UTF8PROC_SHA256`).
Both are permissive and neither is GPL.

### ncurses — MIT/X11-style

Reproduced for completeness, even though nothing of ncurses is actually
bundled (see the table above — the built binary links macOS's own copy):

```
Copyright 2018-2024,2025 Thomas E. Dickey
Copyright 1998-2017,2018 Free Software Foundation, Inc.

Permission is hereby granted, free of charge, to any person obtaining a
copy of this software and associated documentation files (the
"Software"), to deal in the Software without restriction, including
without limitation the rights to use, copy, modify, merge, publish,
distribute, distribute with modifications, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included
in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS
OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.
IN NO EVENT SHALL THE ABOVE COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR
THE USE OR OTHER DEALINGS IN THE SOFTWARE.

Except as contained in this notice, the name(s) of the above copyright
holders shall not be used in advertising or otherwise to promote the
sale, use or other dealings in this Software without prior written
authorization.
```

(Verified from Homebrew's installed `ncurses` `COPYING` file, 2026-09-27.)

## WebRTC AEC3 — bundled on Windows ARM64 (`vori/platform/_apm/_bundled.pyd`)

The echo canceller behind the `wasapi_apm` audio candidate. Built by
`native/aec3/meson.build` from pinned, sha256-verified source (its
`subprojects/*.wrap`) in `.github/workflows/windows-arm64.yml`'s `aec3`
job, with both libraries below linked statically into the one module.
Not yet built for Windows x64 or Linux.

| Component | Version | Licence | Statically linked? |
|---|---|---|---|
| [webrtc-audio-processing](https://gitlab.freedesktop.org/pulseaudio/webrtc-audio-processing) (WebRTC's audio processing module) | 2.1 | BSD 3-Clause, plus WebRTC's additional patent grant | Yes |
| [Abseil](https://abseil.io/) | 20240722.0 | Apache-2.0 | Yes |

Full licence texts, copied from the pinned source trees:

### webrtc-audio-processing / WebRTC — BSD 3-Clause

```
Copyright (c) 2011, The WebRTC project authors. All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are
met:

  * Redistributions of source code must retain the above copyright
    notice, this list of conditions and the following disclaimer.

  * Redistributions in binary form must reproduce the above copyright
    notice, this list of conditions and the following disclaimer in
    the documentation and/or other materials provided with the
    distribution.

  * Neither the name of Google nor the names of its contributors may
    be used to endorse or promote products derived from this software
    without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
"AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

### WebRTC — Additional IP Rights Grant (Patents)

```
Additional IP Rights Grant (Patents)

"This implementation" means the copyrightable works distributed by
Google as part of the WebRTC code package.

Google hereby grants to you a perpetual, worldwide, non-exclusive,
no-charge, irrevocable (except as stated in this section) patent
license to make, have made, use, offer to sell, sell, import,
transfer, and otherwise run, modify and propagate the contents of this
implementation of the WebRTC code package, where such license applies
only to those patent claims, both currently owned by Google and
acquired in the future, licensable by Google that are necessarily
infringed by this implementation of the WebRTC code package. This
grant does not include claims that would be infringed only as a
consequence of further modification of this implementation. If you or
your agent or exclusive licensee institute or order or agree to the
institution of patent litigation against any entity (including a
cross-claim or counterclaim in a lawsuit) alleging that this
implementation of the WebRTC code package or any code incorporated
within this implementation of the WebRTC code package constitutes
direct or contributory patent infringement, or inducement of patent
infringement, then any patent rights granted to you under this License
for this implementation of the WebRTC code package shall terminate as
of the date such litigation is filed.
```

### pffft (in WebRTC) — BSD-style (FFTPACK)

```
Copyright (c) 2013  Julien Pommier ( pommier@modartt.com )

Based on original fortran 77 code from FFTPACKv4 from NETLIB,
authored by Dr Paul Swarztrauber of NCAR, in 1985.

As confirmed by the NCAR fftpack software curators, the following
FFTPACKv5 license applies to FFTPACKv4 sources. My changes are
released under the same terms.

FFTPACK license:

http://www.cisl.ucar.edu/css/software/fftpack5/ftpk.html

Copyright (c) 2004 the University Corporation for Atmospheric
Research ("UCAR"). All rights reserved. Developed by NCAR's
Computational and Information Systems Laboratory, UCAR,
www.cisl.ucar.edu.

Redistribution and use of the Software in source and binary forms,
with or without modification, is permitted provided that the
following conditions are met:

- Neither the names of NCAR's Computational and Information Systems
Laboratory, the University Corporation for Atmospheric Research,
nor the names of its sponsors or contributors may be used to
endorse or promote products derived from this Software without
specific prior written permission.

- Redistributions of source code must retain the above copyright
notices, this list of conditions, and the disclaimer below.

- Redistributions in binary form must reproduce the above copyright
notice, this list of conditions, and the disclaimer below in the
documentation and/or other materials provided with the
distribution.

THIS SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING, BUT NOT LIMITED TO THE WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
NONINFRINGEMENT. IN NO EVENT SHALL THE CONTRIBUTORS OR COPYRIGHT
HOLDERS BE LIABLE FOR ANY CLAIM, INDIRECT, INCIDENTAL, SPECIAL,
EXEMPLARY, OR CONSEQUENTIAL DAMAGES OR OTHER LIABILITY, WHETHER IN AN
ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN
CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS WITH THE
SOFTWARE.
```

### rnnoise (in WebRTC) — BSD 3-Clause

```
Copyright (c) 2017, Mozilla
Copyright (c) 2007-2017, Jean-Marc Valin
Copyright (c) 2005-2017, Xiph.Org Foundation
Copyright (c) 2003-2004, Mark Borgerding

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions
are met:

- Redistributions of source code must retain the above copyright
notice, this list of conditions and the following disclaimer.

- Redistributions in binary form must reproduce the above copyright
notice, this list of conditions and the following disclaimer in the
documentation and/or other materials provided with the distribution.

- Neither the name of the Xiph.Org Foundation nor the names of its
contributors may be used to endorse or promote products derived from
this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
``AS IS'' AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
A PARTICULAR PURPOSE ARE DISCLAIMED.  IN NO EVENT SHALL THE FOUNDATION
OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

### fft (in WebRTC) — permissive (Mark Olesen)

```
/*
 * Copyright(c)1995,97 Mark Olesen <olesen@me.QueensU.CA>
 *    Queen's Univ at Kingston (Canada)
 *
 * Permission to use, copy, modify, and distribute this software for
 * any purpose without fee is hereby granted, provided that this
 * entire notice is included in all copies of any software which is
 * or includes a copy or modification of this software and in all
 * copies of the supporting documentation for such software.
 *
 * THIS SOFTWARE IS BEING PROVIDED "AS IS", WITHOUT ANY EXPRESS OR
 * IMPLIED WARRANTY.  IN PARTICULAR, NEITHER THE AUTHOR NOR QUEEN'S
 * UNIVERSITY AT KINGSTON MAKES ANY REPRESENTATION OR WARRANTY OF ANY
 * KIND CONCERNING THE MERCHANTABILITY OF THIS SOFTWARE OR ITS
 * FITNESS FOR ANY PARTICULAR PURPOSE.
 *
 * All of which is to say that you can do what you like with this
 * source code provided you don't try to sell it as your own and you
 * include an unaltered copy of this message (including the
 * copyright).
 *
 * It is also implicitly understood that bug fixes and improvements
 * should make their way back to the general Internet community so
 * that everyone benefits.
 */
```

### spl_sqrt_floor (in WebRTC) — permissive (Wilco Dijkstra)

```
/*
 * Written by Wilco Dijkstra, 1996. The following email exchange establishes the
 * license.
 *
 * From: Wilco Dijkstra <Wilco.Dijkstra@ntlworld.com>
 * Date: Fri, Jun 24, 2011 at 3:20 AM
 * Subject: Re: sqrt routine
 * To: Kevin Ma <kma@google.com>
 * Hi Kevin,
 * Thanks for asking. Those routines are public domain (originally posted to
 * comp.sys.arm a long time ago), so you can use them freely for any purpose.
 * Cheers,
 * Wilco
 *
 * ----- Original Message -----
 * From: "Kevin Ma" <kma@google.com>
 * To: <Wilco.Dijkstra@ntlworld.com>
 * Sent: Thursday, June 23, 2011 11:44 PM
 * Subject: Fwd: sqrt routine
 * Hi Wilco,
 * I saw your sqrt routine from several web sites, including
 * http://www.finesse.demon.co.uk/steven/sqrt.html.
 * Just wonder if there's any copyright information with your Successive
 * approximation routines, or if I can freely use it for any purpose.
 * Thanks.
 * Kevin
 */
```

### ooura fft (in WebRTC) — permissive (Takuya Ooura)

```
/*
 * http://www.kurims.kyoto-u.ac.jp/~ooura/fft.html
 * Copyright Takuya OOURA, 1996-2001
 *
 * You may use, copy, modify and distribute this code for any purpose (include
 * commercial use) and without fee. Please refer to this package when you modify
 * this code.
 */
```

### Abseil — Apache License 2.0

```

                                 Apache License
                           Version 2.0, January 2004
                        https://www.apache.org/licenses/

   TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION

   1. Definitions.

      "License" shall mean the terms and conditions for use, reproduction,
      and distribution as defined by Sections 1 through 9 of this document.

      "Licensor" shall mean the copyright owner or entity authorized by
      the copyright owner that is granting the License.

      "Legal Entity" shall mean the union of the acting entity and all
      other entities that control, are controlled by, or are under common
      control with that entity. For the purposes of this definition,
      "control" means (i) the power, direct or indirect, to cause the
      direction or management of such entity, whether by contract or
      otherwise, or (ii) ownership of fifty percent (50%) or more of the
      outstanding shares, or (iii) beneficial ownership of such entity.

      "You" (or "Your") shall mean an individual or Legal Entity
      exercising permissions granted by this License.

      "Source" form shall mean the preferred form for making modifications,
      including but not limited to software source code, documentation
      source, and configuration files.

      "Object" form shall mean any form resulting from mechanical
      transformation or translation of a Source form, including but
      not limited to compiled object code, generated documentation,
      and conversions to other media types.

      "Work" shall mean the work of authorship, whether in Source or
      Object form, made available under the License, as indicated by a
      copyright notice that is included in or attached to the work
      (an example is provided in the Appendix below).

      "Derivative Works" shall mean any work, whether in Source or Object
      form, that is based on (or derived from) the Work and for which the
      editorial revisions, annotations, elaborations, or other modifications
      represent, as a whole, an original work of authorship. For the purposes
      of this License, Derivative Works shall not include works that remain
      separable from, or merely link (or bind by name) to the interfaces of,
      the Work and Derivative Works thereof.

      "Contribution" shall mean any work of authorship, including
      the original version of the Work and any modifications or additions
      to that Work or Derivative Works thereof, that is intentionally
      submitted to Licensor for inclusion in the Work by the copyright owner
      or by an individual or Legal Entity authorized to submit on behalf of
      the copyright owner. For the purposes of this definition, "submitted"
      means any form of electronic, verbal, or written communication sent
      to the Licensor or its representatives, including but not limited to
      communication on electronic mailing lists, source code control systems,
      and issue tracking systems that are managed by, or on behalf of, the
      Licensor for the purpose of discussing and improving the Work, but
      excluding communication that is conspicuously marked or otherwise
      designated in writing by the copyright owner as "Not a Contribution."

      "Contributor" shall mean Licensor and any individual or Legal Entity
      on behalf of whom a Contribution has been received by Licensor and
      subsequently incorporated within the Work.

   2. Grant of Copyright License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      copyright license to reproduce, prepare Derivative Works of,
      publicly display, publicly perform, sublicense, and distribute the
      Work and such Derivative Works in Source or Object form.

   3. Grant of Patent License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      (except as stated in this section) patent license to make, have made,
      use, offer to sell, sell, import, and otherwise transfer the Work,
      where such license applies only to those patent claims licensable
      by such Contributor that are necessarily infringed by their
      Contribution(s) alone or by combination of their Contribution(s)
      with the Work to which such Contribution(s) was submitted. If You
      institute patent litigation against any entity (including a
      cross-claim or counterclaim in a lawsuit) alleging that the Work
      or a Contribution incorporated within the Work constitutes direct
      or contributory patent infringement, then any patent licenses
      granted to You under this License for that Work shall terminate
      as of the date such litigation is filed.

   4. Redistribution. You may reproduce and distribute copies of the
      Work or Derivative Works thereof in any medium, with or without
      modifications, and in Source or Object form, provided that You
      meet the following conditions:

      (a) You must give any other recipients of the Work or
          Derivative Works a copy of this License; and

      (b) You must cause any modified files to carry prominent notices
          stating that You changed the files; and

      (c) You must retain, in the Source form of any Derivative Works
          that You distribute, all copyright, patent, trademark, and
          attribution notices from the Source form of the Work,
          excluding those notices that do not pertain to any part of
          the Derivative Works; and

      (d) If the Work includes a "NOTICE" text file as part of its
          distribution, then any Derivative Works that You distribute must
          include a readable copy of the attribution notices contained
          within such NOTICE file, excluding those notices that do not
          pertain to any part of the Derivative Works, in at least one
          of the following places: within a NOTICE text file distributed
          as part of the Derivative Works; within the Source form or
          documentation, if provided along with the Derivative Works; or,
          within a display generated by the Derivative Works, if and
          wherever such third-party notices normally appear. The contents
          of the NOTICE file are for informational purposes only and
          do not modify the License. You may add Your own attribution
          notices within Derivative Works that You distribute, alongside
          or as an addendum to the NOTICE text from the Work, provided
          that such additional attribution notices cannot be construed
          as modifying the License.

      You may add Your own copyright statement to Your modifications and
      may provide additional or different license terms and conditions
      for use, reproduction, or distribution of Your modifications, or
      for any such Derivative Works as a whole, provided Your use,
      reproduction, and distribution of the Work otherwise complies with
      the conditions stated in this License.

   5. Submission of Contributions. Unless You explicitly state otherwise,
      any Contribution intentionally submitted for inclusion in the Work
      by You to the Licensor shall be under the terms and conditions of
      this License, without any additional terms or conditions.
      Notwithstanding the above, nothing herein shall supersede or modify
      the terms of any separate license agreement you may have executed
      with Licensor regarding such Contributions.

   6. Trademarks. This License does not grant permission to use the trade
      names, trademarks, service marks, or product names of the Licensor,
      except as required for reasonable and customary use in describing the
      origin of the Work and reproducing the content of the NOTICE file.

   7. Disclaimer of Warranty. Unless required by applicable law or
      agreed to in writing, Licensor provides the Work (and each
      Contributor provides its Contributions) on an "AS IS" BASIS,
      WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
      implied, including, without limitation, any warranties or conditions
      of TITLE, NON-INFRINGEMENT, MERCHANTABILITY, or FITNESS FOR A
      PARTICULAR PURPOSE. You are solely responsible for determining the
      appropriateness of using or redistributing the Work and assume any
      risks associated with Your exercise of permissions under this License.

   8. Limitation of Liability. In no event and under no legal theory,
      whether in tort (including negligence), contract, or otherwise,
      unless required by applicable law (such as deliberate and grossly
      negligent acts) or agreed to in writing, shall any Contributor be
      liable to You for damages, including any direct, indirect, special,
      incidental, or consequential damages of any character arising as a
      result of this License or out of the use or inability to use the
      Work (including but not limited to damages for loss of goodwill,
      work stoppage, computer failure or malfunction, or any and all
      other commercial damages or losses), even if such Contributor
      has been advised of the possibility of such damages.

   9. Accepting Warranty or Additional Liability. While redistributing
      the Work or Derivative Works thereof, You may choose to offer,
      and charge a fee for, acceptance of support, warranty, indemnity,
      or other liability obligations and/or rights consistent with this
      License. However, in accepting such obligations, You may act only
      on Your own behalf and on Your sole responsibility, not on behalf
      of any other Contributor, and only if You agree to indemnify,
      defend, and hold each Contributor harmless for any liability
      incurred by, or claims asserted against, such Contributor by reason
      of your accepting any such warranty or additional liability.

   END OF TERMS AND CONDITIONS

   APPENDIX: How to apply the Apache License to your work.

      To apply the Apache License to your work, attach the following
      boilerplate notice, with the fields enclosed by brackets "[]"
      replaced with your own identifying information. (Don't include
      the brackets!)  The text should be enclosed in the appropriate
      comment syntax for the file format. We also recommend that a
      file or class name and description of purpose be included on the
      same "printed page" as the copyright notice for easier
      identification within third-party archives.

   Copyright [yyyy] [name of copyright owner]

   Licensed under the Apache License, Version 2.0 (the "License");
   you may not use this file except in compliance with the License.
   You may obtain a copy of the License at

       https://www.apache.org/licenses/LICENSE-2.0

   Unless required by applicable law or agreed to in writing, software
   distributed under the License is distributed on an "AS IS" BASIS,
   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
   See the License for the specific language governing permissions and
   limitations under the License.
```

## NVIDIA cuBLAS — fetched on demand on Linux x64 (`~/.vori/models/accel/cuda12/`)

Not bundled. On a Linux x64 machine whose NVIDIA driver passes Ginu's
driver check, Ginu downloads NVIDIA's own `nvidia-cublas-cu12==12.9.2.10`
wheel from PyPI, verifies its pinned sha256, and unpacks `libcublas.so.12`,
`libcublasLt.so.12` and the wheel's `License.txt` into the folder above.
Only Ginu's speech backend loads them.

### cuBLAS — NVIDIA CUDA Toolkit End User License Agreement (proprietary)

`libcublas.so` and `libcublasLt.so` are listed as distributable in the
EULA's Attachment A. The full agreement is the `License.txt` unpacked beside
the libraries, and https://docs.nvidia.com/cuda/eula/index.html. The read
and its date are recorded in `build/licence-exceptions.toml`
(`[package."nvidia-cublas-cu12"]`). This is the one non-permissive entry in
this file, and it is not part of any installer.

## Fonts and other web assets

`vori-site/licenses/` holds the notices for the marketing site's bundled
fonts and icon sets (Bootstrap Icons, Bricolage Grotesque, IBM Plex,
Instrument Sans, Lexend, Lucide, Platform icons, Syncopate) — a separate
build from the app this file describes.

The app's own web bundle (`vori-web/public/fonts/`) self-hosts three font
families, with the licence text and upstream copyright line beside the font
files:

- Lexend — Copyright 2018 The Lexend Project Authors. SIL Open Font
  License 1.1 (`OFL-Lexend.txt`).
- IBM Plex Mono — Copyright © 2017 IBM Corp. SIL Open Font License 1.1
  (`OFL-IBM-Plex-Mono.txt`).
- Syncopate — Copyright (c) 2010 Brian J. Bonislawsky DBA Astigmatic
  (AOETI). Apache License 2.0 (`LICENSE-Syncopate.txt`).

## Dependency licence audit

Read on 2026-12-08 from the lockfiles in this repository, and checked again
on 2026-12-10 when Ginu moved to the Apache License 2.0. The question each
row answers is whether anything conflicts with distributing Ginu under
Apache-2.0. Ginu could not ship GPL or AGPL code and stay under Apache-2.0
terms as a whole, so those are what the audit looks for. Weak copyleft
(LGPL, MPL) is compatible as long as the library stays a separate,
replaceable component and its own notices travel with it.

| Part | Source of truth | Packages | Copyleft or non-permissive | Conflict? |
|---|---|---|---|---|
| Python runtime | `requirements-<target>.txt` (from `uv.lock`) | 128 across the five targets | `soxr` (LGPL-2.1-or-later), `num2words` (LGPL); `certifi`, `tqdm` (MPL-2.0) | No |
| Python, source install | `uv.lock` | 130 | the same four | No |
| Web UI and site | `pnpm-lock.yaml` | 474 production, 615 in all | `dompurify` (MPL-2.0 OR Apache-2.0, used under Apache-2.0); `@img/sharp-libvips-*` (LGPL-3.0-or-later) | No |
| VS Code extension | `vori-vscode/pnpm-lock.yaml` | 0 production, 153 in all | build tools only | No |
| Desktop shell | `vori-desktop/src-tauri/Cargo.lock` | 538 crates | MPL-2.0: `cssparser`, `cssparser-macros`, `dtoa-short`, `option-ext`, `selectors` | No |
| Android app | `vori-android/gradle/libs.versions.toml` | 66 runtime artifacts | 8 Google artifacts under the Android SDK License or the ML Kit Terms | No |
| iPhone app | `vori-ios/project.yml` | none, system frameworks only | none | No |

Notes on the rows:

- **GPL kept out of Python.** `misaki[en]`, which Kokoro needs, declares
  `phonemizer-fork` and `espeakng-loader`. Both are GPL-3.0-or-later and
  serve only misaki's espeak-ng fallback for words outside its dictionary.
  `build/licence-exceptions.toml` refuses them for release bundles, and
  `pyproject.toml` overrides misaki's metadata so `uv sync` does not install
  them either. Kokoro still loads through
  `tts_kokoro_torch._stub_espeak_if_absent()`. Words outside misaki's
  dictionary are skipped rather than spelled out by espeak-ng. Removing them
  also removed 18 of their own dependencies from the lock. One of those,
  `attrs` (MIT), is imported by Kokoro without being declared, so
  `pyproject.toml` now lists it directly.
- **LGPL in Python.** `soxr` (on every target except Windows ARM64) and
  `num2words` ship as ordinary site-packages in the runtime, each with its
  licence in its `dist-info`. A user can replace either one.
- **LGPL in JavaScript.** `@img/sharp-libvips-*` is the native image library
  behind `sharp`, which only `vori-site` uses, at build time, to resize
  images. Nothing of it reaches the app or the built website.
- **Other JavaScript.** `khroma` (a `mermaid` dependency) reports no licence
  field, and its `license` file is MIT. `argparse` is under the Python-2.0
  licence, which is permissive. Dev-only: `axe-core` (MPL-2.0),
  `caniuse-lite` (CC-BY-4.0), and in the VS Code project `vsce`'s
  Artistic-2.0 helpers, `lightningcss` (MPL-2.0) and Microsoft's
  `@vscode/vsce-sign`, which is a packaging tool and is not shipped.
- **Rust.** `r-efi` is offered as MIT OR Apache-2.0 OR LGPL-2.1-or-later and
  is used under MIT or Apache-2.0. The Rust count covers every target in the
  lockfile, so it overstates what one platform's build links.
- **Android.** 58 of the 66 artifacts are Apache-2.0 (AndroidX, Kotlin,
  Guava's `listenablefuture`, `javax.inject`). The other 8 are Google Play
  services and ML Kit, pulled in by the QR code scanner:
  `play-services-base`, `play-services-basement`, `play-services-tasks` and
  `com.google.android.odml:image` (Android Software Development Kit
  License), and `play-services-code-scanner`, `mlkit:common`,
  `mlkit:vision-common` and `mlkit:barcode-scanning-common` (ML Kit Terms
  of Service). These are proprietary but redistributable inside an app.
  They are not in this repository: Gradle fetches them when the app is
  built. Tests use JUnit 4.13.2 (EPL-1.0), which is not shipped. The Gradle
  wrapper jar is Apache-2.0.

To re-run the audit: `pnpm licenses list --prod --json` (in the root and in
`vori-vscode/`), `cargo metadata --format-version 1` in
`vori-desktop/src-tauri/`, and the installed distributions' metadata for the
packages in `requirements-<target>.txt`.
