# Third-Party Notices & Open-Source Attribution

FossilSafe itself is licensed under the **GNU Affero General Public License v3.0 or later (`AGPL-3.0-or-later`)**. See [LICENSE](./LICENSE) for the full FossilSafe license text.

FossilSafe does **not** alter the license of any upstream component. This document catalogs all direct and transitive third-party components verified in the release build, separated by redistribution scope:

1. **Redistributed / Bundled Runtime Components** (installed via `requirements.txt` and bundled into `frontend/dist/`)
2. **Fonts, Icons & Visual Assets**
3. **External Host / OS Prerequisites** (not bundled in the FossilSafe archive; installed separately by the OS package manager or system administrator)
4. **Development & Test-Only Dependencies** (excluded from prebuilt appliance release archives)
5. **Preserved Copyright Notices & License Texts**
6. **Licensing & Compatibility Review Notes**

The independent promotional site under `website/` is completely excluded from FossilSafe releases and this attribution inventory.

---

## 1. Redistributed / Bundled Runtime Components

### 1.1 Backend Python Runtime Dependencies (`requirements.txt` — 48 pinned packages)

| Package | Version | License | Upstream URL | Role |
|---|---|---|---|---|
| `APScheduler` | `3.11.3` | MIT | https://apscheduler.readthedocs.io/en/3.x/ | Background job scheduler |
| `argon2-cffi` | `25.1.0` | MIT | https://argon2-cffi.readthedocs.io/ | Password hashing |
| `argon2-cffi-bindings` | `26.2.0` | MIT | https://github.com/hynek/argon2-cffi-bindings | Native Argon2 CFFI bindings |
| `bidict` | `0.24.1` | MPL-2.0 | https://bidict.readthedocs.io/ | Bidirectional mapping (Engine.IO/Socket.IO) |
| `blinker` | `1.9.0` | MIT | https://github.com/pallets-eco/blinker | Flask signal dispatch |
| `boto3` | `1.45.2` | Apache-2.0 | https://github.com/boto/boto3 | S3 backup source / catalog sync |
| `botocore` | `1.45.2` | Apache-2.0 | https://github.com/boto/botocore | AWS SDK core for `boto3` |
| `certifi` | `2026.11.20` | MPL-2.0 | https://github.com/certifi/python-certifi | CA bundle for HTTPS requests |
| `cffi` | `2.1.1` | MIT-0 | https://cffi.readthedocs.io/ | C foreign function interface |
| `charset-normalizer` | `3.5.3` | MIT | https://github.com/jawah/charset_normalizer | HTTP charset detection |
| `click` | `8.5.1` | BSD-3-Clause | https://click.palletsprojects.com/ | Flask/CLI argument parsing |
| `cryptography` | `51.0.1` | Apache-2.0 OR BSD-3-Clause | https://cryptography.io/ | Ed25519 signing, TLS & AES primitives |
| `Flask` | `3.1.3` | BSD-3-Clause | https://flask.palletsprojects.com/ | Web API framework |
| `flask-cors` | `6.0.5` | MIT | https://corydolphin.github.io/flask-cors/ | CORS response handling |
| `Flask-SocketIO` | `5.7.3` | MIT | https://github.com/miguelgrinberg/flask-socketio | WebSocket/polling real-time events |
| `Flask-WTF` | `1.3.0` | BSD-3-Clause | https://github.com/pallets-eco/flask-wtf | CSRF protection |
| `gunicorn` | `27.0.1` | MIT | https://gunicorn.org/ | Production WSGI server |
| `h11` | `0.16.0` | MIT | https://github.com/python-hyper/h11 | HTTP/1.1 parser for WebSocket client |
| `idna` | `3.22` | BSD-3-Clause | https://github.com/kjd/idna | Internationalized domain names |
| `itsdangerous` | `2.2.0` | BSD-3-Clause | https://github.com/pallets/itsdangerous | Signed Flask tokens |
| `Jinja2` | `3.1.6` | BSD-3-Clause | https://github.com/pallets/jinja | Flask template rendering |
| `jmespath` | `1.1.0` | MIT | https://github.com/jmespath/jmespath.py | JSON query support for `botocore` |
| `lark` | `1.3.1` | MIT | https://github.com/lark-parser/lark | Parser dependency (`pysnmp`/`pysmi`) |
| `markdown-it-py` | `4.4.0` | MIT | https://github.com/executablebooks/markdown-it-py | Markdown parser (`rich`) |
| `MarkupSafe` | `3.0.4` | BSD-3-Clause | https://github.com/pallets/markupsafe | HTML/XML string escaping |
| `mdurl` | `0.1.2` | MIT | https://github.com/executablebooks/mdurl | Markdown URL helper |
| `pyasn1` | `0.6.5` | BSD-2-Clause | https://github.com/pyasn1/pyasn1 | ASN.1 serialization (`pysnmp`) |
| `pycparser` | `3.12` | BSD-3-Clause | https://github.com/eliben/pycparser | C parser (`cffi`) |
| `pycryptodomex` | `3.24.2` | BSD-2-Clause AND Public Domain | https://www.pycryptodome.org/ | Cryptographic support for SNMPv3 (`pysnmp`) |
| `Pygments` | `2.21.0` | BSD-2-Clause | https://pygments.org/ | Syntax highlighting (`rich`) |
| `PyOTP` | `2.12.5` | MIT | https://github.com/pyauth/pyotp | TOTP 2FA verification |
| `pysmi` | `2.0.1` | BSD-2-Clause | https://github.com/lextudio/pysmi | SNMP MIB compiler (`pysnmp`) |
| `pysnmp` | `7.1.32` | BSD-2-Clause | https://github.com/lextudio/pysnmp | SNMP trap notifications |
| `python-dateutil` | `4.0.0` | BSD-3-Clause | https://github.com/dateutil/dateutil | Date/time parsing |
| `python-engineio` | `4.15.3` | MIT | https://github.com/miguelgrinberg/python-engineio | Engine.IO transport |
| `python-socketio` | `5.20.0` | MIT | https://github.com/miguelgrinberg/python-socketio | Socket.IO server |
| `requests` | `2.34.2` | Apache-2.0 | https://requests.readthedocs.io/ | HTTP client (webhooks, Vault, OIDC) |
| `rich` | `15.0.0` | MIT | https://rich.readthedocs.io/ | Formatted CLI output (`fsafe-cli`) |
| `s3transfer` | `0.19.4` | Apache-2.0 | https://github.com/boto/s3transfer | Multipart S3 transfers |
| `simple-websocket` | `1.1.0` | MIT | https://github.com/miguelgrinberg/simple-websocket | WebSocket transport |
| `typing_extensions` | `4.16.0` | PSF-2.0 | https://github.com/python/typing_extensions | Typing compatibility |
| `tzdata` | `2026.6` | Apache-2.0 | https://github.com/python/tzdata | IANA timezone database |
| `tzlocal` | `5.4.5` | MIT | https://github.com/regebro/tzlocal | Host timezone lookup |
| `urllib3` | `2.8.1` | MIT | https://github.com/urllib3/urllib3 | HTTP connection pooling |
| `websocket-client` | `1.9.2` | Apache-2.0 | https://github.com/websocket-client/websocket-client | WebSocket client support |
| `Werkzeug` | `3.1.9` | BSD-3-Clause | https://werkzeug.palletsprojects.com/ | WSGI utilities and HTTP layer |
| `wsproto` | `1.3.2` | MIT | https://github.com/python-hyper/wsproto | Pure-Python WebSocket state machine |
| `WTForms` | `3.3.2` | BSD-3-Clause | https://github.com/pallets-eco/wtforms | Underlying form handling for `Flask-WTF` |

### 1.2 Frontend Bundled Runtime Dependencies (`frontend/dist/` — 60 packages from `frontend/package-lock.json`)

The production frontend build compiles and bundles the following direct and transitive runtime libraries (build/test-only tools such as Vite, TypeScript, ESLint, and Vitest are **not** bundled into `frontend/dist/`):

- **Direct Runtime Packages:**
  - `react@19.2.0` (MIT) & `react-dom@19.2.0` (MIT) — https://react.dev/
  - `react-router@7.18.8` (MIT) & `react-router-dom@7.18.8` (MIT) — https://reactrouter.com/
  - `@tanstack/react-query@5.90.20` (MIT) & `@tanstack/query-core@5.90.20` (MIT) — https://tanstack.com/query
  - `@radix-ui/react-slot@1.2.4` (MIT) & `@radix-ui/react-compose-refs@1.1.2` (MIT) — https://www.radix-ui.com/
  - `axios@1.22.0` (MIT) — https://axios-http.com/
  - `class-variance-authority@0.7.1` (Apache-2.0) — https://cva.style/
  - `clsx@2.1.1` (MIT) — https://github.com/lukeed/clsx
  - `lucide-react@0.563.0` (ISC; Feather-derived icons MIT) — https://lucide.dev/
  - `qrcode.react@4.2.0` (ISC; embedded `qrcodegen` MIT) — https://github.com/zpao/qrcode.react
  - `react-dropzone@14.4.0` (MIT) — https://react-dropzone.js.org/
  - `socket.io-client@4.8.3` (MIT) — https://socket.io/
  - `tailwind-merge@3.4.0` (MIT) — https://github.com/dcastil/tailwind-merge
- **Transitive Bundled / Lockfile Non-Dev Runtime Packages (44 additional packages):**
  - **MIT:** `@socket.io/component-emitter@3.1.2`, `@types/react@19.2.5`, `agent-base@6.0.2`, `asynckit@0.4.0`, `attr-accept@2.2.5`, `call-bind-apply-helpers@1.0.2`, `combined-stream@1.0.8`, `cookie@1.1.1`, `csstype@3.2.3`, `debug@4.4.3`, `delayed-stream@1.0.0`, `dunder-proto@1.0.1`, `engine.io-client@6.6.9`, `engine.io-parser@5.2.3`, `es-define-property@1.0.1`, `es-errors@1.3.0`, `es-object-atoms@1.1.2`, `es-set-tostringtag@2.1.0`, `file-selector@2.1.2`, `follow-redirects@1.16.3`, `form-data@4.0.7`, `function-bind@1.1.2`, `get-intrinsic@1.3.0`, `get-proto@1.0.1`, `gopd@1.2.0`, `has-symbols@1.1.0`, `has-tostringtag@1.0.2`, `hasown@2.0.4`, `https-proxy-agent@5.0.1`, `js-tokens@4.0.0`, `loose-envify@1.4.0`, `math-intrinsics@1.1.0`, `mime-db@1.52.0`, `mime-types@2.1.35`, `ms@2.1.3`, `object-assign@4.1.1`, `prop-types@15.8.1`, `react-is@16.13.1`, `scheduler@0.27.0`, `set-cookie-parser@2.7.3`, `socket.io-parser@4.2.7`, `ws@8.23.3`, `xmlhttprequest-ssl@2.1.2` (MIT — see Section 5).
  - **0BSD:** `tslib@2.8.1` — https://github.com/microsoft/tslib

Machine-readable `SBOM.cdx.json` (CycloneDX 1.5) and `DEPENDENCY_INVENTORY.json` are generated by `scripts/generate-sbom.py` and included in every release archive.

---

## 2. Fonts, Icons & Visual Assets

- **Icons:** Rendered locally via `lucide-react` (`0.563.0`, ISC/MIT) in `frontend/src/components/ui/AppIcon.tsx` with `aria-hidden` SVGs. No external Google Material Fonts CDN requests exist in the production bundle.
- **Typography:** `frontend/src/index.css` declares `"Inter"` and `"JetBrains Mono"` with local OS fallback stacks (`system-ui`, `sans-serif`, `monospace`). No third-party font files are bundled in `frontend/public/` or loaded from external font CDNs (`scripts/build-release.sh` verifies absence of `fonts.googleapis.com` / `fonts.gstatic.com` in `frontend/dist/`).
- **Logo / Static Media:** `frontend/public/fossilsafe-logo.svg` (and `assets/logo.svg`) are original FossilSafe project assets licensed under FossilSafe's `AGPL-3.0-or-later` license.

---

## 3. External Host / OS Prerequisites (Not Redistributed)

The FossilSafe installer (`install.sh`) expects or installs standard Linux host utilities on the target Debian/Ubuntu appliance via the OS package manager (`apt`), vendor packages, or optional LTFS source build. Tools marked as installed by `install.sh` are added automatically unless `FOSSILSAFE_SKIP_APT=1` is set; other tools remain external host prerequisites when their corresponding features are used. All remain independent external executables invoked via subprocess and are **not** bundled into the FossilSafe release archive:

| Component | Upstream URL | License | Purpose |
|---|---|---|---|
| **LTFS (`LinearTapeFileSystem/ltfs`)** | https://github.com/LinearTapeFileSystem/ltfs | BSD-3-Clause | LTFS tape formatting (`mkltfs`) & mounting (`ltfs`) (vendor or source-built by `install.sh`) |
| Zstandard CLI | https://github.com/facebook/zstd | See the installed package copyright file | External compression and decompression |
| LZ4 CLI | https://github.com/lz4/lz4 | See the installed package copyright file | External compression and decompression |
| `mtx` | https://sourceforge.net/projects/mtx/ | GPL-2.0-or-later | SCSI autoloader / changer movement (installed by `install.sh` when changer detected) |
| `mt-st` | https://github.com/iustin/mt-st | GPL-2.0-or-later | Tape drive positioning & status (installed by `install.sh`) |
| `psmisc` | https://psmisc.sourceforge.net/ | GPL-2.0-or-later | Device ownership checks with fuser (installed by `install.sh`) |
| `sg3-utils` | https://sg.danny.cz/sg/sg3_utils.html | GPL-2.0-or-later AND BSD-3-Clause | SCSI TapeAlert log sense telemetry (installed by `install.sh`) |
| `samba` / `smbclient` / `cifs-utils` | https://www.samba.org/ | GPL-3.0-or-later | SMB/CIFS share streaming & browsing (installed by `install.sh`) |
| `nginx` | https://nginx.org/ | BSD-2-Clause | TLS termination (`443`) & UI/API reverse proxy (installed by `install.sh` in UI mode) |
| `openssl` | https://www.openssl.org/ | Apache-2.0 | Host prerequisite for self-signed TLS certificate generation (`generate-cert.sh`; installed by `install.sh` in UI mode) |
| `gnupg` | https://gnupg.org/ | GPL-3.0-or-later | External GPG utility referenced by legacy `backend/encryption.py` (optional host prerequisite; active software encryption uses Python `cryptography` AES-256-GCM) |
| `stenc` | https://github.com/scsitape/stenc | GPL-2.0-or-later | Optional host prerequisite for LTO native hardware encryption |
| `rclone` / `nfs-common` | https://rclone.org/ | MIT / GPL-2.0-or-later | Optional host prerequisites for rclone/S3 remotes and NFS mounts |
| `python3` (`3.11+`) | https://www.python.org/ | PSF-2.0 | Python interpreter and virtual environment (installed by `install.sh`) |
| `sqlite3` | https://www.sqlite.org/ | Public Domain (SQLite Blessing) | Embedded catalog, job & audit database |

---

## 4. Development & Test-Only Dependencies (Not Redistributed in Appliance Archives)

Used only on developer workstations and maintainer release-build hosts:

- **Python (`requirements-dev.txt` — 12 dev-only packages):** `pytest` (`9.0.3`, MIT), `pytest-asyncio` (`1.3.0`, Apache-2.0), `hypothesis` (`6.177.0`, MPL-2.0), `pip-audit` (`2.10.1`, Apache-2.0), `cyclonedx-python-lib[json-validation]` (`11.14.0`, Apache-2.0), `jsonschema` (`4.26.0`, MIT), `attrs` (`26.1.0`, MIT), `iniconfig` (`2.3.0`, MIT), `jsonschema-specifications` (`2025.9.1`, MIT), `pluggy` (`1.6.0`, MIT), `referencing` (`0.37.0`, MIT), and `rpds-py` (`2026.9.1`, MIT).
- **Frontend (`frontend/package-lock.json` `dev: true`, 351 packages):** Vite (`7.3.8`, MIT), TypeScript (`5.9.3`, Apache-2.0), ESLint (`9.39.4`, MIT), Vitest (`4.1.12`, MIT), Tailwind CSS (`4.1.18`, MIT), `@testing-library/react` (`16.3.2`, MIT), `jsdom` (`29.0.2`, MIT), `@vitejs/plugin-react` (`5.1.4`, MIT), and their build/lint/test transitive dependencies.

---

## 5. Preserved Copyright Notices & Required License Texts

### LTFS Reference Implementation (BSD 3-Clause License)

Upstream: https://github.com/LinearTapeFileSystem/ltfs

```
Copyright (c) 2010-2023, IBM Corporation
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

3. Neither the name of the copyright holder nor the names of its
   contributors may be used to endorse or promote products derived from
   this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

### `pysnmp` (`7.1.32` — BSD 2-Clause License)

```
Copyright (c) 2005-2020, Ilya Etingof <etingof@gmail.com>
Copyright (c) 2022-2026, LeXtudio Inc. <support@lextudio.com>
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

 * Redistributions of source code must retain the above copyright notice,
   this list of conditions and the following disclaimer.

 * Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE
LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
POSSIBILITY OF SUCH DAMAGE.
```

### `Flask-WTF` (`1.3.0`) & `WTForms` (`3.3.2`) — BSD 3-Clause License

```
Copyright 2008-2010 WTForms

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are
met:

1.  Redistributions of source code must retain the above copyright
    notice, this list of conditions and the following disclaimer.

2.  Redistributions in binary form must reproduce the above copyright
    notice, this list of conditions and the following disclaimer in the
    documentation and/or other materials provided with the distribution.

3.  Neither the name of the copyright holder nor the names of its
    contributors may be used to endorse or promote products derived from
    this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
"AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A
PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED
TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR
PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF
LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING
NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

### `pycryptodomex` (`3.24.2` — BSD 2-Clause & Public Domain)

Source code originating from PyCrypto is dedicated to the Public Domain (`https://unlicense.org`); direct contributions to PyCryptodome are licensed under the BSD 2-Clause License (`LICENSE.rst` in package dist-info).

### `lucide-react` (`0.563.0` — ISC License & MIT License for Feather portions)

```
ISC License

Copyright (c) for portions of Lucide are held by Cole Bemis 2013-2026 as part of Feather (MIT). All other copyright (c) for Lucide are held by Lucide Contributors 2026.

Permission to use, copy, modify, and/or distribute this software for any
purpose with or without fee is hereby granted, provided that the above
copyright notice and this permission notice appear in all copies.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES
WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR
ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN
ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF
OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.

---

The MIT License (MIT) (for portions derived from Feather)

Copyright (c) 2013-2026 Cole Bemis
```

### `qrcode.react` (`4.2.0` — ISC License & MIT License for embedded QR Code Generator)

```
ISC License

Copyright (c) 2015, Paul O’Shannessy

Permission to use, copy, modify, and/or distribute this software for any
purpose with or without fee is hereby granted, provided that the above
copyright notice and this permission notice appear in all copies.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES
WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR
ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN
ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF
OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.

This product bundles QR Code Generator, which is available under a "MIT" license.
```

### `xmlhttprequest-ssl` (`2.1.2` — MIT License)

```
Copyright (c) 2010 passive.ly LLC

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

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

### Bundled Frontend Copyright Notices (`frontend/dist/`)

The following copyright notices and applicable permissive license texts accompany the runtime JavaScript libraries compiled into `frontend/dist/`:

#### React, React DOM & Scheduler (`react@19.2.0`, `react-dom@19.2.0`, `scheduler@0.27.0` — MIT License)

```
MIT License

Copyright (c) Meta Platforms, Inc. and affiliates.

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

#### Additional Bundled Direct Frontend Libraries (MIT / Apache-2.0 / 0BSD)

All MIT-licensed libraries below incorporate the standard MIT permission/disclaimer text shown above with their respective copyright notices verified from `frontend/node_modules/*/LICENSE*` and package metadata:

- **`react-router` / `react-router-dom` (`7.18.8`, MIT):**
  `Copyright (c) React Training LLC 2015-2019` · `Copyright (c) Remix Software Inc. 2020-2021` · `Copyright (c) Shopify Inc. 2022-2023`
- **`@tanstack/react-query` / `@tanstack/query-core` (`5.90.20`, MIT):**
  `Copyright (c) 2021-present Tanner Linsley`
- **`@radix-ui/react-slot` / `@radix-ui/react-compose-refs` (`1.2.4` / `1.1.2`, MIT):**
  `Copyright (c) 2022 WorkOS`
- **`axios` (`1.22.0`, MIT):**
  `Copyright (c) 2014-present Matt Zabriskie & Collaborators`
- **`clsx` (`2.1.1`, MIT):**
  `Copyright (c) Luke Edwards`
- **`react-dropzone` (`14.4.0`, MIT):**
  `Copyright (c) 2018 Param Aggarwal`
- **`socket.io-client` (`4.8.3`, MIT):**
  `Copyright (c) 2014-present Guillermo Rauch and Socket.IO contributors`
- **`tailwind-merge` (`3.4.0`, MIT):**
  `Copyright (c) 2021 Dany Castillo`
- **`class-variance-authority` (`0.7.1`, Apache License 2.0):**
  Licensed under Apache License, Version 2.0 (https://www.apache.org/licenses/LICENSE-2.0).
- **`tslib` (`2.8.1`, 0BSD License):**
  `Copyright (c) Microsoft Corporation.` — Permission to use, copy, modify, and/or distribute this software for any purpose with or without fee is hereby granted (`0BSD`).

### Python Runtime Copyright Notices & License Texts (`requirements.txt`)

- **Pallets Projects (`Flask@3.1.3`, `Werkzeug@3.1.9`, `click@8.5.1`, `Jinja2@3.1.6`, `MarkupSafe@3.0.4`, `itsdangerous@2.2.0` — BSD-3-Clause):**
  `Copyright 2007-2014 Pallets` — Distributed under the standard BSD 3-Clause License (see BSD 3-Clause terms above).
- **Gunicorn (`27.0.1`, MIT):** `2009-2026 (c) Benoît Chesneau` · `2009-2015 (c) Paul J. Davis`
- **APScheduler (`3.11.3`, MIT):** `Copyright (c) Alex Grönholm`
- **argon2-cffi (`25.1.0`, MIT):** `Copyright (c) 2015 Hynek Schlawack and the argon2-cffi contributors`
- **python-socketio (`5.20.0`, MIT) / python-engineio / simple-websocket:** `Copyright (c) 2015 Miguel Grinberg`
- **rich (`15.0.0`, MIT):** `Copyright (c) 2020 Will McGugan`
- **urllib3 (`2.8.1`, MIT):** `Copyright (c) 2008-2020 Andrey Petrov and contributors.`
- **cffi (`2.1.1`, MIT-0):** `MIT No Attribution`
- **boto3 (`1.45.2`), botocore (`1.45.2`), s3transfer (`0.19.4`), requests (`2.34.2`) — Apache License 2.0:**
  Distributed under Apache License, Version 2.0 (https://www.apache.org/licenses/LICENSE-2.0).
- **cryptography (`51.0.1`, `Apache-2.0 OR BSD-3-Clause`):** Dual-licensed under Apache License 2.0 or BSD-3-Clause (`LICENSE.APACHE` / `LICENSE.BSD`).
- **bidict (`0.24.1`, MPL-2.0) & certifi (`2026.11.20`, MPL-2.0):** `Copyright 2009-2026 Joshua Bronson` (`bidict`); Mozilla Public License Version 2.0 (`https://www.mozilla.org/en-US/MPL/2.0/`).

### Additional License Location Notes

Complete upstream `LICENSE*` and `NOTICE` texts for every transitive dependency are distributed alongside installed Python package `.dist-info/licenses/` metadata and `frontend/node_modules/` manifests when built or installed from `requirements.txt` and `frontend/package-lock.json`.

---

## 6. Licensing & Compatibility Review Notes

For maintainer and legal compliance review:

1. **AGPL-3.0-or-later Compatibility of Runtime Dependencies:**
   - **Permissive licenses** (MIT, MIT-0, 0BSD, BSD-2-Clause, BSD-3-Clause, Apache-2.0, ISC, PSF-2.0, Public Domain): All are compatible with incorporating into a larger work licensed under `AGPL-3.0-or-later` (note: under `AGPL-3.0-or-later` §7/§13, Apache-2.0 patent and notice terms apply alongside AGPLv3 without conflict).
   - **Weak copyleft (`MPL-2.0` — `bidict` `0.24.1`, `certifi` `2026.11.20`):** Under MPL-2.0 §3.3, MPL-2.0 code may be combined into a "Larger Work" governed by a "Secondary License" (explicitly including GNU AGPLv3 or later, unless flagged as "Incompatible With Secondary Licenses"). Neither `bidict` nor `certifi` adds that incompatibility notice, making them compatible with `AGPL-3.0-or-later` while preserving file-level MPL-2.0 notices for unmodified MPL-2.0 files.
   - **Dual-licensed cryptography (`cryptography` `51.0.1`):** Offered under `Apache-2.0 OR BSD-3-Clause`; either option is `AGPL-3.0-or-later` compatible.
   - **Zero GPL-only/proprietary incompatibility detected** in redistributed runtime Python packages or bundled frontend assets.
2. **Metadata Normalization Resolved During Audit:**
   - `pysnmp` `7.1.32` leaves the PEP 621 `License` field blank in `METADATA` while distributing `LICENSE.rst` (BSD-2-Clause).
   - `Flask-WTF` `1.3.0` and `WTForms` `3.3.2` list `Copyright 2010 WTForms` / `Copyright 2008 WTForms` in the `License` field while shipping BSD-3-Clause `LICENSE.rst`.
   - `xmlhttprequest-ssl` `2.1.2` omits `license` from `frontend/package-lock.json` (using deprecated `licenses: [{"type": "MIT"}]` in `package.json` plus a verbatim MIT `LICENSE` file).
   - `scripts/generate-sbom.py` explicitly maps these verified cases so generated CycloneDX SBOMs (`SBOM.cdx.json`) contain zero unresolved `UNKNOWN` runtime licenses.
3. **External Copyleft System Tools (`mtx`, `mt-st`, `sg3-utils`, `samba`/`smbclient`, `gnupg`):**
   - These remain standalone OS executables invoked via `subprocess` over standard CLI/OS process boundaries rather than statically/dynamically linked into FossilSafe's Python codebase, and are **not** redistributed inside FossilSafe release tarballs.
4. **Development-Only OpenAPI 3.0.x Meta-Schema (`scripts/schemas/openapi-3.0.json`):**
   - Official OpenAPI Specification v3.0 JSON Schema (`https://spec.openapis.org/oas/3.0/schema/2021-09-28`, Apache License 2.0, Copyright The Linux Foundation / OpenAPI Initiative), used exclusively by local verification tooling (`scripts/check_docs.py`, `backend/tests/test_documentation_parity.py`) and **excluded** from appliance release tarballs.
