# Third-party notices

TrendCraft is released under the MIT licence (see [`LICENSE`](LICENSE)). It ships two sets of files made by others, and it runs on open-source Python packages that are installed, not copied into this repository. This page lists each one with its licence.

## Files in this repository

| What | Where | Licence | Full text |
|---|---|---|---|
| Noto Sans, Regular and SemiBold (release NotoSans-v2.015), unchanged. Embedded in the order PDF. Copyright 2022 The Noto Project Authors. | `app/fonts/NotoSans-Regular.ttf`, `app/fonts/NotoSans-SemiBold.ttf` | SIL Open Font License 1.1 | [`app/fonts/noto-sans-licence.txt`](app/fonts/noto-sans-licence.txt) |
| Google Material Symbols Rounded, 24px SVG paths, wrapped as symbols in the icon sprite. Upstream commit and source names are recorded in the licence file and the sprite. | `app/templates/partials/_icons.html` | Apache License 2.0 | [`app/static/icons-licence.txt`](app/static/icons-licence.txt) |

## Python packages

Versions are the pins in `requirements.txt` and `requirements-dev.txt`. Each licence is quoted as the installed package declares it in its own metadata (the `License-Expression` field, else the `License` field, else its classifiers), read with `importlib.metadata`. Where the metadata is missing, vague or contradicts itself, the table says so; the licence file shipped inside the package is then the one that applies.

### Runtime (`requirements.txt`)

These are installed on the web app.

| Package | Version | Licence as declared | Note |
|---|---|---|---|
| fastapi | 0.165.0 | MIT | |
| starlette | 1.10.0 | BSD-3-Clause | |
| uvicorn (with the `standard` extra) | 0.38.0 | BSD-3-Clause | |
| gunicorn | 23.0.0 | MIT | Declared in the `License` field. |
| Jinja2 | 3.1.6 | Unclear | No licence field. The classifier says only "BSD License"; the shipped `LICENSE.txt` is a BSD-style licence. |
| psycopg (with the `binary` extra) | 3.2.13 | LGPL-3.0-only | Used as an unmodified library. |
| psycopg-pool | 3.2.7 | LGPL-3.0-only | Used as an unmodified library. |
| uvicorn-worker | 0.4.0 | Unclear | The metadata disagrees with itself: `License-Expression` says BSD-3-Clause, the classifier says MIT. The shipped `LICENSE.md` is a BSD-style licence. |
| python-multipart | 0.0.34 | Apache-2.0 | |
| tzdata | 2026.6 | Apache-2.0 | Declared in the `License` field. |
| reportlab | 4.4.4 | "BSD license (see license.txt for details)" | Declared in that wording; the exact BSD variant is in the shipped `LICENSE`. |

### Installed with the runtime packages

Not named in `requirements.txt`, but pulled in by the packages above and installed on the web app with them. Their versions are not pinned: these are the versions installed in the development environment when this list was made, and a later build may pick newer ones.

| Package | Version | Licence as declared | Note |
|---|---|---|---|
| annotated-doc | 0.0.7 | MIT | |
| annotated-types | 0.8.0 | MIT | |
| anyio | 4.16.0 | MIT | |
| charset-normalizer | 3.5.3 | MIT | |
| click | 8.5.1 | BSD-3-Clause | |
| h11 | 0.16.0 | MIT | |
| httptools | 0.9.0 | MIT | |
| idna | 3.20 | BSD-3-Clause | |
| MarkupSafe | 3.0.4 | BSD-3-Clause | |
| opentelemetry-api | 1.45.2 | Apache-2.0 | Installed because fastapi requires it; the portal sends no telemetry. |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause | |
| pillow | 13.0.0 | MIT-CMU | |
| psycopg-binary | 3.2.13 | LGPL-3.0-only | Unclear in part: the wheel also bundles compiled libraries (libpq, OpenSSL and others) that carry their own licences, which its metadata does not list. |
| pydantic | 2.14.4 | MIT | |
| pydantic-core | 2.50.5 | MIT | |
| python-dotenv | 1.2.4 | BSD-3-Clause | |
| PyYAML | 6.0.4 | MIT | |
| typing-extensions | 4.16.0 | PSF-2.0 | |
| typing-inspection | 0.4.5 | MIT | |
| uvloop | 0.23.0 | Unclear | The `License` field says "MIT License"; the classifiers name both the Apache and MIT licences, and the package ships both texts. |
| watchfiles | 1.3.0 | MIT | |
| websockets | 17.4 | BSD-3-Clause | |

### Development and checks (`requirements-dev.txt`)

Used by `./check.sh` and the test suites only. None of these is installed on the web app.

| Package | Version | Licence as declared | Note |
|---|---|---|---|
| pytest | 8.4.2 | MIT | |
| httpx | 0.28.1 | BSD-3-Clause | |
| httpx2 | 2.16.2 | BSD-3-Clause | |
| playwright | 1.56.0 | Apache-2.0 | The browsers it downloads for the browser suite have their own licences. |
| certifi | 2026.11.20 | MPL-2.0 | Installed with httpx. |
| greenlet | 3.5.6 | MIT AND PSF-2.0 | Installed with playwright. |
| httpcore | 1.0.9 | BSD-3-Clause | Installed with httpx. |
| httpcore2 | 2.16.2 | BSD-3-Clause | Installed with httpx2. |
| iniconfig | 2.3.1 | MIT | Installed with pytest. |
| pluggy | 1.7.0 | MIT | Installed with pytest. |
| pyee | 13.0.1 | MIT | Installed with playwright. |
| Pygments | 2.21.0 | BSD-2-Clause | Installed with pytest. |
| truststore | 0.10.5 | MIT | Installed with httpx2. |

## Other tools

`./check.sh` fetches TypeScript 5.9.3 through npm for the JavaScript type check. It is not installed on the web app or kept in this repository; its package declares the Apache-2.0 licence.
