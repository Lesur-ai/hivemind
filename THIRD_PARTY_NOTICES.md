# Third-Party Notices

Hivemind is licensed under the Apache License, Version 2.0 (see [`LICENSE`](LICENSE)).
This file records the provenance and licenses of incorporated source, browser
assets and the standalone ingestion CLI's build dependency. The Portal's
compiled dependency inventory is linked below.

Notices follow the files distributed with Hivemind. The former standalone
Graph browser interface and its exclusive assets are no longer distributed.
Core libraries and fonts still shipped with the Portal retain their notices.

## Graph Memory — Hivemind's embedded `long` runtime

The engine in `services/graph-memory/` is **maintained and developed by
Lesur.AI as part of Hivemind**. It has been substantially modified since its
initial import; the imported release is not the current Hivemind implementation.

### Historical source provenance

| Field | Value |
| --- | --- |
| Original source repository | https://github.com/cloud-temple/graph-memory |
| Initial imported commit | `ae9afb0b95d449b68a8fb3ca3e70674b8f26eeb8` |
| Initial imported release | v3.2.0 |
| Import date | 2026-06-29 |
| License | Apache License, Version 2.0; original text retained in [`services/graph-memory/LICENSE`](services/graph-memory/LICENSE) |

The repository URL records the historical origin of the import. Original
license and source notices are preserved. The retained
`services/graph-memory/VERSION` value (`3.2.0`) identifies the import baseline,
not Hivemind's product version.

### Modifications maintained by Lesur.AI

The imported runtime has been integrated and extended in this repository.
The following summarizes the modified areas; it is not a runtime configuration
guide or a promise to track future upstream releases. Directory entries cover
the changed and added files in that area; named files are examples, not an
exhaustive per-file delta. Full paths below are relative to
`services/graph-memory/`; abbreviated filenames share the directory introduced
in their row.

| Area | Modified or added files |
| --- | --- |
| Translated, revised and added bundled ontology definitions | `ONTOLOGIES/` |
| Runtime adaptations and Hivemind-added modules | `src/mcp_memory/`, including `ontology_library.py` and `space_backup.py` |
| Core models, ontology handling, annotations, snapshots and temporal data | `src/mcp_memory/core/`, including `models.py`, `ontology.py`, `chunk_annotation.py`, `chunk_render.py`, `ontology_selection.py`, `ontology_setup.py`, `ontology_validator.py`, `personal.py`, `selective_admission.py`, `space_snapshot.py`, `space_snapshot_records.py` and `temporal.py` |
| Hivemind service identity and tool integration | `src/mcp_memory/server.py`, `src/mcp_memory/config.py`, `src/mcp_memory/configuration.py` |
| Core authority and caller-bridge integration | `src/mcp_memory/auth/`, including `native_reader.py`, `core_authority.py`, `s3_token_validator.py`, `context.py` and `middleware.py` |
| Import-light package initialization | `src/mcp_memory/auth/__init__.py`, `src/mcp_memory/core/__init__.py` |
| Document storage, ownership validation and backup/restore | `src/mcp_memory/core/storage.py`, `local_objects.py`, `validators.py`, `graph.py`, `backup.py` |
| Shared inference and outbound transport | `src/mcp_memory/core/inference_runtime.py`, `egress.py`, `extractor.py`, `embedder.py` |
| Ontology construction and ingestion | `src/mcp_memory/core/ontology_construction.py`, `automatic_ontology.py`, `ingest_queue.py`, `ingest_pipeline.py`, `chunker.py` |
| Vector identity and reindex maintenance | `src/mcp_memory/core/vector_store.py`, `maintenance.py`, `reindex.py` |
| Removed standalone browser interface, REST API and browser credentials | Former `src/mcp_memory/static/`; `src/mcp_memory/auth/middleware.py` retains backend authentication and health/readiness only |
| Hivemind image, dependency pins and configuration reference | `Dockerfile`, `requirements.txt`, `requirements.lock`, `.env.example` |

The directory is an import of runtime source, not a mirror of the original
repository. Hivemind owns its Compose topology, build and release process.
The old Graph console and its exclusive browser dependencies have been removed.
The embedded engine serves MCP, health/readiness and Hivemind's internal backend
endpoints; the Portal is Hivemind's browser interface.

## Portal compiled consumer

Hivemind uses the React Portal. Its `@lesur-ai/hivemind-ui` archive is
maintained by Lesur.AI and distributed under the separate
[standing compiled-package grant](third_party/hivemind-ui/DS-DISTRIBUTION-GRANT.txt).
The exact version, source and digests are recorded in
[`provenance.json`](third_party/hivemind-ui/provenance.json). Its private source
is not redistributed; the grant is not inferred from Hivemind's Apache license
or the package's `UNLICENSED` field.

The generated [Portal notices](src/live_mem/static/portal/THIRD_PARTY_NOTICES.txt)
and [manifest](src/live_mem/static/portal/manifest.json) record the incorporated
runtime dependencies and their licenses, including coss/Origin UI, Phosphor
derived icons, Instrument Sans, React, React DOM, scheduler, Base UI, Floating
UI, the D3 force-layout libraries and `qr`. These generated files are the
inventory for the compiled bundle; they are not replaced by this summary.

The Portal uses the bundled `InstrumentSans.woff2` and
`InstrumentSans-Italic.woff2` for application typography, and the separately
retained Newsreader font for its wordmark. See [the build contract](docs/PORTAL_BUILD.md).
The shared browser libraries and retained fonts below are distributed alongside
the compiled Portal.

## Marked — Portal Markdown

| Field | Value |
| --- | --- |
| Upstream repository | https://github.com/markedjs/marked |
| Upstream package | `marked` 12.0.2 |
| Import date | 2026-09-21 |
| License | MIT; the complete upstream [license file](src/live_mem/static/vendor/marked.LICENSE), including its original Markdown notice, is distributed with Core |
| Modifications | None — official minified browser bundle |

The Portal loads Marked through `admin-react.html`; React readers use its shared
Markdown renderer. The [Core inventory](src/live_mem/static/vendor/README.md)
records the exact artifact and license provenance. The former Graph-only Marked
15.0.12 and vis-network bundles are no longer distributed.

## DOMPurify — Portal Markdown

| Field | Value |
| --- | --- |
| Upstream repository | https://github.com/cure53/DOMPurify |
| Upstream release | [3.4.15](https://github.com/cure53/DOMPurify/releases/tag/3.4.15) |
| Import date | 2026-09-17 |
| Copyright | Cure53 and other contributors (upstream bundle header retained verbatim) |
| License | Apache-2.0 or MPL-2.0, as offered by upstream; the upstream [Apache-2.0 license text](src/live_mem/static/vendor/purify.LICENSE) is included verbatim beside the runtime copy |
| Modifications | None — official minified browser bundle |

The Portal loads DOMPurify alongside Marked through `admin-react.html` for
sanitized Markdown rendering. Core's `/admin` and `/live` are compatibility
redirects to the Portal. The [Core inventory](src/live_mem/static/vendor/README.md)
records the exact distribution URL and SHA-384 checksum.

## Vendored fonts — `src/live_mem/static/fonts/`

Instrument Sans is covered by the generated Portal notices above. This separate
directory still contains the three font families used by the legacy CSS and
Newsreader for the Portal wordmark. `admin-react.html` still loads `admin.css`,
which declares Space Grotesk, Hanken Grotesk and JetBrains Mono; the files are
also included by the Core package and image. Their notices remain applicable
regardless of which migrated screen currently renders them.

These are unmodified prebuilt Latin-subset WOFF2 files. Their recorded sources
and hashes are in the [font inventory](src/live_mem/static/fonts/README.md).
All four families use the SIL Open Font License, Version 1.1; license references
and copyright notices follow.

### Space Grotesk

| Field | Value |
| --- | --- |
| Files vendored | `space-grotesk-600.woff2`, `space-grotesk-700.woff2` |
| Upstream repository | https://github.com/floriankarsten/space-grotesk |
| Upstream copyright (verbatim from `OFL.txt`) | `Copyright 2020 The Space Grotesk Project Authors (https://github.com/floriankarsten/space-grotesk)` |
| License | SIL Open Font License, Version 1.1 (full text included in [OFL-space-grotesk.txt](src/live_mem/static/fonts/OFL-space-grotesk.txt)) |
| Modifications | None — WOFF2 latin subset (`U+0000–00FF` plus `œ`/`Œ`, curly quotes, dashes, ellipsis) as distributed by Google Fonts, unmodified, no self-subsetting |

### Hanken Grotesk

| Field | Value |
| --- | --- |
| Files vendored | `hanken-grotesk-400.woff2`, `hanken-grotesk-500.woff2`, `hanken-grotesk-600.woff2` |
| Upstream repository | https://github.com/marcologous/hanken-grotesk |
| Upstream copyright (verbatim from `OFL.txt`) | `Copyright 2021 The Hanken Grotesk Project Authors (https://github.com/marcologous/hanken-grotesk)` |
| License | SIL Open Font License, Version 1.1 (full text included in [OFL-hanken-grotesk.txt](src/live_mem/static/fonts/OFL-hanken-grotesk.txt)) |
| Modifications | None — WOFF2 latin subset (`U+0000–00FF` plus `œ`/`Œ`, curly quotes, dashes, ellipsis) as distributed by Google Fonts, unmodified, no self-subsetting |

### JetBrains Mono

| Field | Value |
| --- | --- |
| Files vendored | `jetbrains-mono-400.woff2`, `jetbrains-mono-600.woff2` |
| Upstream repository | https://github.com/JetBrains/JetBrainsMono |
| Upstream copyright (verbatim from `OFL.txt`) | `Copyright 2020 The JetBrains Mono Project Authors (https://github.com/JetBrains/JetBrainsMono)` |
| License | SIL Open Font License, Version 1.1 (full text included in [OFL-jetbrains-mono.txt](src/live_mem/static/fonts/OFL-jetbrains-mono.txt)) |
| Modifications | None — WOFF2 latin subset (`U+0000–00FF` plus `œ`/`Œ`, curly quotes, dashes, ellipsis) as distributed by Google Fonts, unmodified, no self-subsetting |

### Newsreader — Hivemind wordmark

| Field | Value |
| --- | --- |
| File vendored | `src/live_mem/static/fonts/newsreader-latin.woff2` |
| Upstream repository | https://github.com/productiontype/Newsreader |
| Copyright | Copyright 2020 The Newsreader Project Authors (http://github.com/productiontype/Newsreader) |
| License | SIL Open Font License, Version 1.1; full text retained in `src/live_mem/static/fonts/OFL-newsreader.txt` |
| Modifications | None; normal Latin variable WOFF2 reused byte-for-byte from the existing Lesur.ai website bundle on 2026-10-25; exact hash in `static/fonts/README.md` |
| Use | Product wordmark only, Newsreader 500; application components keep Instrument Sans |

---

## Standalone ingestion CLI — `gopkg.in/yaml.v3` v3.0.1

`tools/hivemind-ingest` links this Go YAML parser at build time; its source is
not vendored. The version and module checksums are pinned in `go.mod` and
`go.sum`. Upstream: <https://github.com/go-yaml/yaml/tree/v3.0.1>.

The upstream license is preserved verbatim in
[`tools/hivemind-ingest/LICENSE.yaml-v3`](tools/hivemind-ingest/LICENSE.yaml-v3).
The libyaml-derived files listed there are MIT-licensed (copyright Kirill
Simonov); the remaining files are Apache-2.0-licensed (copyright Canonical
Ltd). These licenses apply to different files, rather than offering a choice
of license for the entire dependency.

## js-yaml — ontology preview and editor

The Portal still loads the unmodified js-yaml 4.3.0 browser distribution at
`src/live_mem/static/vendor/js-yaml.min.js`. Upstream:
[Nodeca js-yaml](https://github.com/nodeca/js-yaml), MIT, copyright Vitaly Puzrin,
Alex Kocharin, Yaroslav Halchenko and contributors. The complete upstream
[MIT license](src/live_mem/static/vendor/js-yaml.LICENSE) is included.
The npm integrity and browser artifact hash are recorded in
[the vendor README](src/live_mem/static/vendor/README.md). Hivemind's ontology
preview and editor wrappers are its own code; the parser bytes are unmodified.
