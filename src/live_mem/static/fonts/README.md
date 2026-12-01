# Fonts — vendored WOFF2 binaries

These files are prebuilt, unmodified **latin subset** WOFF2 binaries. The
legacy families below were downloaded from Google Fonts; Newsreader was reused
from the existing Lesur.ai website bundle as documented in its own section.
All are committed at vendoring time — no runtime
CDN fetch (`docs/SECURITY.md` §3.5; CSP `default-src 'self'`), no
self-subsetting, no renaming. Same rationale as `static/vendor/README.md`
(reproducible, audit-able, CSP-strict self-hosting), applied to fonts
instead of JS libraries. Full license/upstream-repository detail lives in
`THIRD_PARTY_NOTICES.md`; this file pins the exact binaries.

## Bundled licenses

The complete licenses below are copied byte-for-byte from the Google Fonts
repository, the distributor of these unmodified font binaries. Their copyright
notices match the recorded font-family provenance. Original whitespace and line
endings are preserved. These files accompany the fonts in the Core package and
container; an upstream link alone is not the distributed license.

| Local license | Upstream source | Upstream Git blob SHA-1 | SHA-256 |
| --- | --- | --- | --- |
| [OFL-space-grotesk.txt](OFL-space-grotesk.txt) | [Space Grotesk](https://github.com/google/fonts/blob/main/ofl/spacegrotesk/OFL.txt) | `cb512b9af44ff61e75e1aad387b7424cdfab36a3` | `564ce565c371c5e5bbf286006565a7c9aa55a9f56e7ca58d56e05d649dd61a72` |
| [OFL-hanken-grotesk.txt](OFL-hanken-grotesk.txt) | [Hanken Grotesk](https://github.com/google/fonts/blob/main/ofl/hankengrotesk/OFL.txt) | `9c8185d846e13882e03bdd700743e717e67189dc` | `e02ccb89a86839b22feff7872ff5cc355cc0f58318d29eee20e2cf83a612f16d` |
| [OFL-jetbrains-mono.txt](OFL-jetbrains-mono.txt) | [JetBrains Mono](https://github.com/google/fonts/blob/main/ofl/jetbrainsmono/OFL.txt) | `821a3dac22aff15a1f1c9689a1d79c45bb58ca39` | `b2fe5e8987594e9ffd1d2ca52a2f5d73eb8335243893c5d6254b5ad69269591d` |

Newsreader's existing license is listed in its section below. When adding or
updating a font, include its matching full license in the same change.

## Pinned files

| File | Family | Weight | SHA-384 (base64) |
| --- | --- | --- | --- |
| `space-grotesk-600.woff2` | Space Grotesk | 600 | `UglM4y3uagIx+6rBW+5RRW5QEstMHpJATYPvjywetDYAySJDZkmPFZMMbhamYkPe` |
| `space-grotesk-700.woff2` | Space Grotesk | 700 | `dzNBpK7RDu9924/vftG9SLd0DYqA0R0++LY8OV8n2QiTkmPXhBEeVd9d1ARQGnmX` |
| `hanken-grotesk-400.woff2` | Hanken Grotesk | 400 | `swtRzCzR/B/QU/+t0y5GXqx5yXWJNgbZCKpW+jISW+P9+/ALRKFqBjHZPkIUMxBS` |
| `hanken-grotesk-500.woff2` | Hanken Grotesk | 500 | `nGJ+ZKxfQkUlxO9ka8kOCXxov9ePdqOqU8k4RG3RdY5CG8evgwM77VGIDvTtAzrj` |
| `hanken-grotesk-600.woff2` | Hanken Grotesk | 600 | `GCtbIWtw6ac+II9tcjrqo2z5xOOZxAykVWievl3MWNjIJx5K+Q8xi8P6QzCiWRDs` |
| `jetbrains-mono-400.woff2` | JetBrains Mono | 400 | `/4dCc3INKaFZBsZMku6bd44i8Gr1uXW1GYvdcNjsbHXHh2nGnk9G4RAhHf8hx3GT` |
| `jetbrains-mono-600.woff2` | JetBrains Mono | 600 | `CJcnMceWe1sniaYjmkgYIY3CKU5deQQZc389ekYG19zjKrIwnEmdCyVrjyXxdad+` |

Retrieved: 2026-07-09, via the Google Fonts CSS2 API (one single-weight
request per family+weight — batching multiple weights in one request can
silently collapse to duplicate variable-font URLs, so each weight was
fetched separately to guarantee a distinct static instance per file).

## Procedure to update or add a weight

```bash
cd src/live_mem/static/fonts
FAMILY_QUERY='Space+Grotesk'  # replace with the reviewed family query
WEIGHT=600                   # replace with the reviewed weight
curl -fsSL -H "User-Agent: Mozilla/5.0" \
  "https://fonts.googleapis.com/css2?family=${FAMILY_QUERY}:wght@${WEIGHT}&display=swap"
# extract the woff2 URL from the returned @font-face block (latin subset,
# unicode-range starting U+0000-00FF) and download it:
FONT_URL='https://fonts.gstatic.com/path/from-the-reviewed-css-response.woff2'
OUTPUT_FILE='space-grotesk-600.woff2'
curl -fsSLo "$OUTPUT_FILE" "$FONT_URL"

# verify + record the new hash
openssl dgst -sha384 -binary "$OUTPUT_FILE" | openssl base64 -A
```

Update this table and `THIRD_PARTY_NOTICES.md`'s "Vendored fonts" section
together. Do not self-subset or modify the font binaries: always use the
prebuilt Google Fonts artifact as-is so the recorded hashes and OFL provenance
remain reviewable from the public repository alone.

## Hivemind wordmark — Newsreader

The React Portal wordmark uses Newsreader 500; DS controls and body text remain Instrument
Sans. The unmodified normal Latin variable WOFF2 (400–600, optical-size axis)
was reused on 2026-10-25 from the existing Lesur.ai website `fonts/` bundle,
which retains the Google Fonts CSS declaration. It is not a locally subsetted
or renamed font. No runtime CDN request is made.

| File | Family | Weights | SHA-384 (base64) |
| --- | --- | --- | --- |
| `newsreader-latin.woff2` | Newsreader | 400–600 (wordmark 500) | `gfOhA7UR3aqFGTvTbiLDgc6ZbdeYGd9PietacSynGNOexTVy66xjL7NEWZLoWoiw` |

Copyright 2020 The Newsreader Project Authors
(https://github.com/productiontype/Newsreader).
Full SIL Open Font License 1.1: [`OFL-newsreader.txt`](OFL-newsreader.txt).
