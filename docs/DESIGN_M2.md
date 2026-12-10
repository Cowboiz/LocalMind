# LocalMind — M2 Design Contract: Secure, Deterministic Document Ingestion

Status: **APPROVED — M2.2 design-ready** · amendment 2 (2026-12-08): all design decisions
D1–D10 settled (§16); review items R1–R8 resolved. Exact parser dependency pins were approved in
M2.3a (§9.1) · Baseline `f087adb` (Security Gates A and B) · 2026-12-08

**Implementation status (amendment 3, M2.4-T4, 2026-12-10).** M2.2 to M2.4-T3 are implemented and
integrated on `feature/chat-m1` (last code commit `b362a97`). Where the text and the accepted code
disagreed, the text now records the implemented behaviour; §16.3 lists the alignment. The ingestion
package is **stable for synthetic testing only**. The §16.1 gates (D1, D4, L-4 libxml2, M3 deletion
safety) are open: no real document may be processed, and nothing in M2 is production-ready.

**Final M2 acceptance (M2.5, 2026-12-10).** The synthetic acceptance tests were integrated in
`06d8abf` (T4 documentation: `621ec74`). M2 means the ingestion engine passed **synthetic**
acceptance. It does not authorize processing real personal documents, and it does not claim that
every security risk has been removed.
Scope: M2 only — PathGuard, FileDiscovery, parsers (PDF, DOCX, TXT), normalization, Chunker,
typed errors, and a pure `ingest_file()` pipeline. **Out of scope:** embeddings, Chroma, SQLite
`documents`/`index_jobs` tables, API routes, background jobs, RAG, frontend (M3–M4), OCR (post-MVP).

Sources reviewed: PRD §4.2/§5, ARCHITECTURE §3/§4.2/§6/§7/§8/§9, API_CONTRACT (Documents & Indexing,
citation shape), TASKS M2/M3, `src/localmind/config.py`, `pyproject.toml`.

---

## 1. Design principles

1. **Pure and offline.** M2 code is a library: input = an approved directory or file, output =
   immutable data objects. No network, no database, no global state, no model calls.
2. **Fail closed, at the right scope.** A per-file problem is a typed `IngestionError` that
   becomes a per-file result; one bad file never stops discovery or the batch (PRD "Reliability").
   A problem with an approved **root** (missing, changed, unreadable, unsupported) is a
   `RootRejected` job-level failure that propagates: the job stops and nothing is marked deleted
   (§11).
3. **One read, one truth.** A file is opened once through a validated handle, read once into memory
   (bounded), hashed from those exact bytes, and parsed from those bytes. Parsers never receive a
   path, so the content hashed is the content parsed.
4. **Deterministic.** Same bytes + same pipeline version → byte-identical `ParsedDocument` and chunks,
   including ids, on every run and machine (no locale, time, randomness or dict-order dependence).
5. **Provenance everywhere.** Every character of a chunk can be traced back to a page (PDF) or block
   (DOCX/TXT) and a character range, which M4 needs for citations.
6. **Privacy in logs and errors.** Logs and error messages contain only controlled identifiers
   (`directory_id`, `path_ref`), typed codes, counts, sizes and durations. Never document content,
   raw parser or OS exception messages, file names, or absolute paths (§11).

---

## 2. System architecture

```mermaid
flowchart LR
    subgraph Config[".env (owner only)"]
        AD["LOCALMIND_APPROVED_DIRS<br/>id → absolute local path"]
        LIM["Ingestion limits<br/>chunk size/overlap, max MB, pages…"]
    end

    subgraph ING["src/localmind/ingestion (M2, pure library)"]
        PG["PathGuard<br/>canonical roots, path policy,<br/>validated open (handle checks)"]
        FD["FileDiscovery<br/>bounded, sorted walk<br/>no link following"]
        RD["read_validated()<br/>bounded read + SHA-256"]
        PR["Parser registry<br/>pdf · docx · txt"]
        NM["normalize<br/>NFC, newlines, controls"]
        CH["Chunker<br/>deterministic, provenance"]
        PL["pipeline.ingest_file()<br/>guard → read → parse → chunk"]
        ER["errors.py<br/>typed IngestionError codes"]
    end

    subgraph Later["M3 / M4 (not in M2)"]
        IS["IndexingService"]
        EMB["Ollama embed"]
        VS["Chroma"]
        DB["SQLite documents"]
        RAG["RagService citations"]
    end

    AD --> PG
    LIM --> PL
    FD --> PG
    PL --> PG --> RD --> PR --> NM --> CH
    PR -. raises .-> ER
    PG -. raises .-> ER
    IS -->|"discover(dir_id)"| FD
    IS -->|"ingest_file(dir_id, rel_path)"| PL
    IS --> EMB --> VS
    IS --> DB
    RAG -->|"chunk_id, page, char range"| VS
```

**Trust boundaries:** (1) `.env` is trusted, written only by the owner. (2) The *contents and
structure* of approved directories are **untrusted**: any file may be malicious, any entry may be
a link, and entries may change while we read them. (3) Parser libraries are trusted code processing
untrusted input, so their resource use is bounded from outside (§7).

---

## 3. Ingestion sequence (one file)

```mermaid
sequenceDiagram
    participant IS as Caller (tests now, IndexingService in M3)
    participant PL as pipeline.ingest_file
    participant PG as PathGuard
    participant OS as Filesystem
    participant P as Parser (pdf/docx/txt)
    participant N as normalize
    participant C as Chunker

    IS->>PL: ingest_file(guard, dir_id, rel_path, limits)
    PL->>PG: open_validated(dir_id, rel_path)
    PG->>OS: stat(root) and compare identity, volume and filesystem type
    alt root missing, changed, unreadable or unsupported
        PG-->>IS: raise RootRejected (job-level, propagates through ingest_file)
    end
    PG->>PG: lexical policy (UNC, device, ADS, reserved, excluded names, .., trailing dot/space)
    PG->>OS: lstat every component from the root (no reparse points, no excluded or hidden entries)
    PG->>OS: os.open(O_RDONLY | O_BINARY | O_NOINHERIT)
    PG->>OS: fstat(handle) + GetFinalPathNameByHandleW(handle)
    PG->>PG: final path within the root? same identity? regular? nlink==1? size ≤ limit? attributes?
    alt any per-file check fails
        PG-->>PL: raise PathRejected(code) (handle closed)
        PL-->>IS: IngestionResult(status="failed", error=code)
    end
    PL->>OS: bounded block read until EOF or st_size+1 bytes
    PL->>OS: fstat(same handle): size, mtime and identity unchanged?
    PL->>PL: sha256(bytes read)
    PL->>P: parse(bytes, limits)   [no path, no filesystem access]
    alt encrypted / corrupt / over limit / no text
        P-->>PL: raise IngestionError(code)
        PL-->>IS: IngestionResult(status="failed" or "no_text", error=code)
    else
        P-->>PL: raw blocks (page/block provenance)
        PL->>N: normalize(blocks)
        N-->>PL: ParsedDocument (text + block spans)
        PL->>C: chunk(document, limits)
        C-->>PL: tuple[DocumentChunk, ...]
        PL-->>IS: IngestionResult(status="parsed", chunks, pipeline_fingerprint)
    end
    Note over IS,PL: Any exception that is neither IngestionError nor RootRejected is a bug and propagates
```

---

## 4. Package structure

```
src/localmind/ingestion/
├── __init__.py        public API re-exports (discover, ingest_file, models, errors)
├── errors.py          IngestionError hierarchy + ErrorCode enum (stable codes)
├── models.py          frozen dataclasses: IngestionLimits, DiscoveredFile, TextBlock,
│                      ParsedDocument, DocumentChunk, ErrorInfo, IngestionResult, DiscoveryReport;
│                      pipeline_fingerprint(), pipeline_version()
├── path_guard.py      PathGuard, ValidatedFile (lexical policy, component walk, validated open/read)
├── _winfs.py          Windows-only ctypes helpers: GetFinalPathNameByHandleW, attribute constants
├── discovery.py       discover(): bounded, sorted, non-following directory walk
├── normalize.py       Unicode/whitespace normalization (NORMALIZER_VERSION)
├── parsers/
│   ├── __init__.py    re-exports parse_pdf / parse_docx / parse_txt and their version constants
│   │                  (no registry object: pipeline.py dispatches on the validated file_type)
│   ├── pdf.py         pypdf, per page (PDF_PARSER_VERSION)
│   ├── docx.py        zip pre-check + python-docx, body order paragraphs + tables
│   └── txt.py         BOM / UTF-8 / cp1258 / cp1252 decoding chain
├── chunker.py         deterministic splitter (CHUNKER_VERSION), stable chunk ids
└── pipeline.py        ingest_file(): guard → read → hash → parse → normalize → chunk

tests/unit/ingestion/
├── conftest.py        tmp approved roots, limits fixtures, Windows capability probes
├── builders.py        synthetic PDF (stdlib, hand-written objects) / DOCX (python-docx) / TXT
├── test_path_guard.py test_path_guard_windows.py test_discovery.py
├── test_parser_pdf.py test_parser_docx.py test_parser_txt.py test_normalize.py
├── test_chunker.py    test_fingerprint.py    test_pipeline.py    test_error_contract.py
```

No binary fixtures are committed. Every fixture is generated in a temporary directory from
synthetic text at test time.

---

## 5. Module interfaces and data contracts

All models are `@dataclass(frozen=True, slots=True)`; collections are tuples. All of them pass
`mypy --strict`.

### 5.1 Limits (`models.py`)

```python
@dataclass(frozen=True, slots=True)
class IngestionLimits:
    max_file_bytes: int = 50 * 1024 * 1024       # LOCALMIND_MAX_FILE_MB (existing in docs)
    max_pdf_pages: int = 2_000
    max_document_chars: int = 5_000_000          # after normalization
    max_chunks_per_document: int = 10_000
    max_docx_entries: int = 2_000                # zip members
    max_docx_uncompressed_bytes: int = 200 * 1024 * 1024   # sum of declared sizes
    max_docx_ratio: int = 100                    # per member, applies when member > 1 MiB
    max_txt_bytes: int = 20 * 1024 * 1024
    max_discovery_files: int = 20_000            # candidate files returned
    max_discovery_entries: int = 200_000         # directory entries examined
    max_discovery_depth: int = 32
    chunk_size: int = 1_000
    chunk_overlap: int = 150
```

The settings exposed in `.env` (M2.2, `config.py`) are `LOCALMIND_CHUNK_SIZE`,
`LOCALMIND_CHUNK_OVERLAP`, `LOCALMIND_MAX_FILE_MB`, `LOCALMIND_MAX_PDF_PAGES` and
`LOCALMIND_MAX_DISCOVERY_FILES`. The others stay code constants. Validation:
`200 ≤ chunk_size ≤ 4000`, `0 ≤ chunk_overlap ≤ chunk_size // 4`, `1 ≤ max_file_mb ≤ 200`.

### 5.2 PathGuard (`path_guard.py`)

```python
@dataclass(frozen=True, slots=True)
class RootIdentity:
    volume_serial: int        # os.stat(canonical).st_dev   (must be non-zero)
    file_id: int              # os.stat(canonical).st_ino   (must be non-zero; 64- or 128-bit)
    drive_type: int           # GetDriveTypeW(drive root): DRIVE_FIXED or DRIVE_REMOVABLE only
    filesystem: str           # GetVolumeInformationW: "NTFS" or "ReFS" only

@dataclass(frozen=True, slots=True)
class ApprovedRoot:
    directory_id: str
    configured: Path          # as written in .env (never logged)
    canonical: str            # final-path form "X:\...", on-disk case, no "\\?\" prefix, no case folding
    identity: RootIdentity    # captured once at construction, re-verified before every use (§6.1)

@dataclass(frozen=True, slots=True)
class ProtectedLocations:     # trusted inputs built by the application, never from requests (§6.1)
    data_dir: Path
    repository_root: Path | None
    python_prefix: Path

class PathGuard:
    def __init__(self, roots: Mapping[str, Path], protected: ProtectedLocations,
                 limits: IngestionLimits) -> None: ...
        # validates and identifies every root once; any problem → RootRejected(ROOT_REJECTED)
    def verify_root(self, directory_id: str) -> ApprovedRoot: ...
        # re-stat + identity/volume/filesystem comparison → RootRejected(ROOT_UNAVAILABLE | ROOT_CHANGED)
    def check_relative(self, directory_id: str, rel_path: str) -> str: ...
        # lexical policy only (§6.2); returns rel_path unchanged (exact spelling) or raises PathRejected
    def open_validated(self, directory_id: str, rel_path: str) -> ValidatedFile: ...
        # verify_root + full per-file policy + handle checks; caller must close (context manager)

@dataclass(frozen=True, slots=True)
class ValidatedFile:            # context manager owning the OS handle
    directory_id: str
    rel_path: str               # exact on-disk spelling, "/" separators: used for physical access
    path_key: str               # NFC(rel_path): logical identity (§6.5), never used to open files
    path_ref: str               # "p_" + sha256(directory_id \x1f path_key)[:16]: the only path id in logs
    final_path: str             # from the handle; returned to M3 for the documents.path column, never logged
    size: int
    mtime_ns: int
    file_id: tuple[int, int]    # (st_dev, st_ino) of the open handle
    file_type: Literal["pdf", "docx", "txt"]
    def read_all(self) -> bytes: ...   # bounded by size + 1 (§6.3); raises FileChanged
```

The rules are in §6. The API (M3) only ever passes `directory_id` plus a `rel_path` that discovery
produced. Raw absolute paths are never accepted from a client. `RootRejected` is **not** a subclass
of `IngestionError` (§5.7).

### 5.3 FileDiscovery (`discovery.py`)

```python
@dataclass(frozen=True, slots=True)
class DiscoveredFile:
    directory_id: str
    rel_path: str               # exact on-disk spelling, "/" separators (physical access)
    path_key: str               # NFC(rel_path) (logical identity, chunk ids, DB uniqueness)
    path_ref: str               # log-safe identifier (§5.2)
    file_type: Literal["pdf", "docx", "txt"]
    size: int
    mtime_ns: int

@dataclass(frozen=True, slots=True)
class DiscoveryReport:
    directory_id: str
    complete: bool                              # True only if every rule in "Completeness" holds
    incomplete_reasons: tuple[str, ...]         # sorted codes, e.g. ("DIRECTORY_UNREADABLE", "ENTRY_LIMIT")
    files: tuple[DiscoveredFile, ...]           # sorted by (path_key, rel_path) code points
    skipped: tuple[tuple[str, int], ...]        # sorted (reason code, count); no names, no content
    entries_examined: int

def discover(guard: PathGuard, directory_id: str) -> DiscoveryReport: ...
    # raises RootRejected for any root-level problem (job-level); never raises per entry
```

**Walk.**
- It walks iteratively with an explicit stack (no recursion), using `os.scandir`. Entries are
  classified from `DirEntry` data and `entry.stat(follow_symlinks=False)`. Nothing is followed: any
  entry with `FILE_ATTRIBUTE_REPARSE_POINT` (junction, symlink, mount point, cloud placeholder,
  dedup stub) or `S_ISLNK` is skipped with reason `REPARSE_POINT`.
- **Exclusions (D10, approved).** The same predicate is used by `open_validated` (§6.2/§6.3), so a
  direct read cannot reach what discovery excludes. Files *and* directories are excluded when any
  of these holds:
  - the entry has the `FILE_ATTRIBUTE_HIDDEN` or `FILE_ATTRIBUTE_SYSTEM` attribute (`HIDDEN_OR_SYSTEM`);
  - its name starts with `.` (`DOT_NAME`), for example `.git`, `.venv`, `.env`;
  - its name matches a temporary pattern (`TEMPORARY`): `~$*`, `~*.tmp`, `*.tmp`, `*.temp`,
    `*.partial`, `*.crdownload`, `.~lock.*#`, `Thumbs.db`, `desktop.ini`, `$RECYCLE.BIN`,
    `System Volume Information`. Patterns are compared case-insensitively (ASCII folding only).

  Excluded directories are not descended into. Other skips: names failing the lexical policy
  (`INVALID_NAME`); extensions outside `{.pdf, .docx, .txt}` (`UNSUPPORTED_TYPE`, ASCII
  case-insensitive); files larger than `max_file_bytes` (`FILE_TOO_LARGE`, counted so the user can
  see it); normalized-name collisions (`NORMALIZED_NAME_COLLISION`, §6.5).

**Bounds (actual enumeration and memory).**
- Every entry yielded by `scandir` counts toward `max_discovery_entries` *before* it is classified,
  including skipped ones. When the count is reached, the current `scandir` iterator is closed
  immediately, the stack is discarded, and the report is incomplete with `ENTRY_LIMIT`.
- Directories deeper than `max_discovery_depth` are not opened (`DEPTH_LIMIT`).
- More than `max_discovery_files` accepted files stops the walk (`FILE_LIMIT`).
- Memory is therefore bounded by `max_discovery_entries` entry records plus the stack. No
  directory is ever listed without the counter running.

**Determinism.**
- Within each directory, entries are collected and then sorted by the code points of
  `NFC(name)`, then by the raw `name`. Sub-directories are visited in that order. The final
  `files` tuple is sorted by `(path_key, rel_path)` code points.
- Sorting uses no locale and no case folding, so it does not depend on Unicode casing tables.
- A **complete** discovery of an unchanged tree gives byte-identical reports across runs,
  regardless of the filesystem's enumeration order.

**Completeness.** `complete=True` only if:
- no bound was hit;
- every directory that was not excluded was enumerated successfully;
- the root identity (§6.1) was verified both before and after the walk.

Otherwise `complete=False`, and `incomplete_reasons` contains one or more of:
- `ENTRY_LIMIT`, `DEPTH_LIMIT`, `FILE_LIMIT`;
- `DIRECTORY_UNREADABLE`: `PermissionError` or `OSError` on a sub-directory. The directory is
  counted and skipped; the error message is never logged.

**Incomplete results.**
- `files` then holds the accepted files from the directories that *were* enumerated, sorted as
  above.
- When a bound cuts a directory part-way, the set of files can depend on enumeration order, so an
  incomplete report is deterministic in order but **not** in content.
- M3 may index the listed files: each one is re-validated at read time.
- M3 **must not** mark any document deleted, or otherwise reconcile deletions, from a report with
  `complete=False`. This rule also applies when discovery raised `RootRejected`. It is a hard rule
  in the M3 acceptance tests.

Root-level problems raise `RootRejected` and stop the job: the root is missing (`ROOT_UNAVAILABLE`),
has changed (`ROOT_CHANGED`), or cannot be read at all (`ROOT_UNAVAILABLE`). Discovery only lists
files; it never reads their contents.

### 5.4 ParsedDocument, TextBlock (`models.py`)

```python
BlockKind = Literal["page", "paragraph", "heading", "table", "text"]

@dataclass(frozen=True, slots=True)
class TextBlock:
    index: int                  # 0-based, document order
    kind: BlockKind
    page: int | None            # 1-based physical PDF page; None for DOCX/TXT
    heading_level: int | None   # DOCX only: "Title" = 0, "Heading N" = N; None otherwise.
                                # Always test with `is not None`: 0 is a real level (H-0).
    char_start: int             # offsets into ParsedDocument.text (code points, [start, end))
    char_end: int

@dataclass(frozen=True, slots=True)
class ParsedDocument:
    file_type: Literal["pdf", "docx", "txt"]
    source_sha256: str          # of the exact bytes parsed
    text: str                   # normalized; blocks joined by "\n\n"
    blocks: tuple[TextBlock, ...]
    page_count: int | None      # PDF only
    empty_pages: tuple[int, ...]# PDF pages with no extractable text (partial scans)
    encoding: str | None        # TXT only: "utf-8", "utf-8-sig", "utf-16", "cp1258", "cp1252"
    parser_version: str         # e.g. "pdf-1"
    normalizer_version: str     # "norm-1"
    warnings: tuple[str, ...]   # sorted, de-duplicated codes only, e.g. "PDF_UNMAPPED_GLYPHS",
                                # "DOCX_TEXTBOX_IGNORED", "DOCX_HEADER_FOOTER_OMITTED"
```

**Offset semantics (amendment 1):**
- All `char_start` / `char_end` values in `TextBlock` and `DocumentChunk` are half-open
  `[start, end)` indices of **Unicode code points** into `ParsedDocument.text`, the text *after*
  decoding and normalization (§7). They equal Python `str` indices.
- They are **not** byte offsets into the source file, **not** positions in the parser's raw output,
  and **not** UTF-16 code units. A JavaScript client highlighting by offset must convert, because
  astral characters count as 1 here and 2 in JS. M4 cuts snippets on the server, so no conversion
  is needed there.
- The only link back to the original file is coarse: the PDF page, or the DOCX/TXT block index.
  Normalization removes and merges characters, so exact positions in the original are not tracked.
- Offsets are meaningful only together with the `pipeline_fingerprint` (§8.4) that produced them.

Invariants (tested), resolving the earlier block-span inconsistency:
- Normalization (§7) runs **per block**. The document text is then built as
  `text = "\n\n".join(block_texts)`, and the spans are assigned during that join. So
  `text[b.char_start:b.char_end] == block_text` exactly, and consecutive blocks are separated by
  exactly `"\n\n"` (`blocks[i+1].char_start == blocks[i].char_end + 2`).
- A block's own text is non-empty, has no leading or trailing whitespace, and may contain single
  newlines and paragraph breaks (`"\n\n"`, never `"\n\n\n"`). For example, a PDF page contains its
  paragraphs, and table rows are joined by `"\n"`. Block boundaries are therefore found from the
  spans, never by searching `text` for `"\n\n"`.
- `text` satisfies `unicodedata.normalize("NFC", text) == text`. It contains no `\r`, no lone
  surrogates, and no controls other than `\n` and `\t`.
- Normalization is idempotent: `normalize(normalize(x)) == normalize(x)`.

### 5.5 DocumentChunk (`models.py`)

```python
@dataclass(frozen=True, slots=True)
class DocumentChunk:
    chunk_id: str               # stable id, §8.4
    chunk_index: int            # 0-based within the document
    text: str                   # == document.text[char_start:char_end]
    char_start: int
    char_end: int
    page_start: int | None      # equal to page_end in M2 (chunks never cross pages)
    page_end: int | None
    block_start: int            # first/last TextBlock index covered
    block_end: int
    heading_path: tuple[str, ...]  # DOCX nearest enclosing headings (≤ 3, each ≤ 120 chars)
    text_sha256: str            # of `text` (UTF-8): lets M4 verify a citation snapshot
    pipeline_fingerprint: str   # "pf1_…" (§8.4), identical for every chunk of a document
    pipeline_version: str       # human-readable label only, never compared
```

Implemented interfaces (`chunker.py`, M2.4-T2):

```python
CHUNKER_VERSION = "chunk-1"
CHUNK_ID_SCHEME = "cid-1"

def chunk_document(document: ParsedDocument, *, directory_id: str, path_key: str,
                   fingerprint: str, limits: IngestionLimits) -> tuple[DocumentChunk, ...]: ...
    # ValueError if not 200 <= chunk_size <= 4000 or not 0 <= chunk_overlap <= chunk_size // 4;
    # () for a document without blocks; TOO_MANY_CHUNKS before the chunk that would exceed the limit

def chunk_id(*, directory_id: str, path_key: str, source_sha256: str, fingerprint: str,
             chunk_index: int, char_start: int, char_end: int) -> str: ...
    # ValueError if a field contains "\x1f", path_key is empty / not NFC / starts with "/" /
    # contains "\\", source_sha256 is not 64 lowercase hex, fingerprint is not pf1_ + 24 hex,
    # or an integer is negative or char_end < char_start
```

`chunk_document` trusts the `fingerprint` it is given: the caller must pass
`pipeline_fingerprint(document.file_type, limits)`, which `ingest_file` does. The algorithm and
the heading policy are recorded in §8.2.1.

### 5.6 Pipeline result (`pipeline.py`)

```python
@dataclass(frozen=True, slots=True)
class IngestionResult:
    directory_id: str
    rel_path: str               # exact spelling (physical)
    path_key: str               # NFC identity
    path_ref: str               # log-safe id
    status: Literal["parsed", "no_text", "failed"]  # maps 1:1 to documents.status in M3
    file_type: str | None
    size: int | None
    final_path: str | None      # for the documents.path column; never logged
    source_sha256: str | None
    pipeline_fingerprint: str | None   # set whenever file_type is known, including failures after parsing began
    document: ParsedDocument | None
    chunks: tuple[DocumentChunk, ...]
    error: ErrorInfo | None     # ErrorInfo(code, safe_message, retryable); never content or paths
    warnings: tuple[str, ...] = ()   # M2.4-T1: last field, immutable default; parsed → the
                                     # document's warnings; no_text → NoExtractableText.warnings

def pipeline_fingerprint(file_type: Literal["pdf", "docx", "txt"], limits: IngestionLimits) -> str: ...
    # in models.py; the ONLY implementation of §8.4; M3 calls it to decide "unchanged" before
    # reading a file and must never rebuild the fingerprint itself

def ingest_file(guard: PathGuard, directory_id: str, rel_path: str,
                limits: IngestionLimits) -> IngestionResult: ...
    # exported from localmind.ingestion
```

**Orchestration (implemented, M2.4-T3).** `ingest_file`:
1. calls `guard.open_validated(directory_id, rel_path)` exactly once, with the exact `rel_path`;
   nothing else touches the filesystem, and nothing is reopened;
2. computes `pipeline_fingerprint(vf.file_type, limits)`;
3. enforces the **per-call** `limits.max_file_bytes` on the validated size (`FILE_TOO_LARGE`),
   in addition to the guard's own construction-time limit (§6.3 step 4);
4. reads once with `read_all()` and **closes the handle before parsing**; the context manager
   also closes it on every failure path;
5. dispatches on the validated `file_type` to `parse_pdf`, `parse_docx` or `parse_txt`, which
   parse the same bytes once;
6. checks that `document.source_sha256` equals the hash of the validated read and that
   `document.file_type` equals the validated type; a mismatch is a bug and raises `RuntimeError`;
7. calls `chunk_document` with the validated `path_key` and the fingerprint from step 2.

The pipeline itself logs nothing. Results contain only picklable values (D1); a trusted in-process
pickle round trip of parsed, no_text, failed and invalid-path results is tested.

**Result semantics and metadata by failure stage (implemented, M2.4-T3).**

| Stage reached | Typical codes | `status` | `rel_path`, `path_key`, `path_ref` | `file_type`, `size`, `final_path`, `pipeline_fingerprint` | `source_sha256` | `document`, `chunks` | `warnings` |
|---|---|---|---|---|---|---|---|
| Success | — | `parsed` | from the `ValidatedFile` | set | set | set | `document.warnings` |
| Rejected before a `ValidatedFile` exists | `INVALID_PATH`, `OUTSIDE_ROOT`, `NOT_FOUND`, `UNSUPPORTED_TYPE`, guard `FILE_TOO_LARGE`, `HARD_LINK`, … | `failed` | `rel_path` as given; `path_key`, `path_ref` from `_path_identifiers` (§6.5) | `None` | `None` | `None`, `()` | `()` |
| Validated, not read | per-call `FILE_TOO_LARGE`, `FILE_CHANGED` | `failed` | from the `ValidatedFile` | set | `None` | `None`, `()` | `()` |
| Read, parsing or chunking failed | `CORRUPT_DOCUMENT`, `ENCRYPTED`, `ENCRYPTED_UNSUPPORTED`, `TOO_MANY_PAGES`, `TOO_MUCH_TEXT`, `ZIP_LIMIT`, `TOO_MANY_CHUNKS`, … | `failed` | from the `ValidatedFile` | set | set | `None`, `()` | `()` |
| Read, no letters or digits | `NO_TEXT` | `no_text` | from the `ValidatedFile` | set | set | `None`, `()` | `NoExtractableText.warnings` |

There is never a partial document or a partial chunk list: any result other than `parsed` has
`document=None` and `chunks=()`. `error` is `ErrorInfo(exc.code, exc.safe_message,
exc.retryable)`, built from the exception's fixed fields; exception text is never stringified into
a result.

**Error scope (R6):**
- `ingest_file` converts **only** `IngestionError` subclasses (per-file problems) into a result
  with `status` `failed` or `no_text` (approved option A, implemented in M2.4-T3). It never
  catches `Exception` or `BaseException` broadly, and M2 defines no `INTERNAL_ERROR`.
- `RootRejected` derives from a separate base class, `IngestionJobError`. It is never caught by
  `ingest_file`: it propagates, and M3 stops the job without reconciling deletions.
- Any other exception is a bug and propagates, so tests catch it. This includes a
  `PackageNotFoundError` from `pipeline_fingerprint` and the `RuntimeError` of step 6 above.
  `INTERNAL_ERROR` is an **M3 job-boundary** concern: M3's per-file safety net records
  `failed / INTERNAL_ERROR`, logging only the exception *class name* (§16.3).

### 5.7 Typed errors (`errors.py`)

```python
class IngestionError(Exception):        # per-file → becomes an IngestionResult
    code: ErrorCode             # StrEnum, stable, documented in API_CONTRACT in M3
    status: Literal["failed", "no_text"]
    retryable: bool
    def __init__(self, code: ErrorCode, safe_message: str | None = None) -> None: ...
    # safe_message defaults to the fixed sentence for the code; args == (code, safe_message)
    # __str__/__repr__ return only "<code>: <safe_message>"; never chained library text

class NoExtractableText(IngestionError):
    status = "no_text"
    def __init__(self, code: ErrorCode, safe_message: str | None = None, *,
                 warnings: tuple[str, ...] = ()) -> None: ...
    # self.warnings = tuple(sorted(set(warnings)))   (M2.4-T1)

class IngestionJobError(Exception):     # job-level → propagates, never a per-file result
    code: ErrorCode
    directory_id: str

class RootRejected(IngestionJobError): ...
```

| Class | Codes | Status | Retryable |
|---|---|---|---|
| `PathRejected` | `OUTSIDE_ROOT`, `UNC_OR_DEVICE_PATH`, `ALTERNATE_DATA_STREAM`, `RESERVED_NAME`, `INVALID_PATH`, `EXCLUDED_NAME` (D10: hidden/system, dot-name or temporary, in any component), `LINK_OR_REPARSE_POINT`, `HARD_LINK`, `NOT_REGULAR_FILE`, `CLOUD_PLACEHOLDER`, `NOT_FOUND`, `PERMISSION_DENIED` | failed | `NOT_FOUND`, `PERMISSION_DENIED`: yes; others no |
| `RootRejected` (`IngestionJobError`, **job-level**, propagates) | `ROOT_REJECTED` (at construction: not a directory, drive root or mount point, remote/network or unclassifiable volume, unsupported filesystem, protected-location overlap, root overlap, unreadable metadata), `ROOT_UNAVAILABLE` (missing or unreadable at run time), `ROOT_CHANGED` (identity, volume or filesystem differs from construction) | job fails; nothing is marked deleted | `ROOT_UNAVAILABLE`: yes |
| `UnsupportedFile` | `UNSUPPORTED_TYPE`, `LEGACY_OR_ENCRYPTED_OFFICE` (OLE container), `BINARY_TEXT_FILE` | failed | no |
| `ResourceLimitExceeded` | `FILE_TOO_LARGE`, `TOO_MANY_PAGES`, `TOO_MUCH_TEXT`, `TOO_MANY_CHUNKS`, `ZIP_LIMIT` | failed | no |
| `FileChanged` | `FILE_CHANGED` (size or mtime differs after the read) | failed | **yes** |
| `EncryptedDocument` | `ENCRYPTED` (password required), `ENCRYPTED_UNSUPPORTED` (cipher needs `cryptography`, D2) | failed | no |
| `CorruptDocument` | `CORRUPT_DOCUMENT` (parser raised; the library message is **not** surfaced) | failed | no |
| `NoExtractableText` | `NO_TEXT` | **no_text** | no |
| `ParseTimeout` | `PARSE_TIMEOUT`, `PARSER_CRASHED` (raised by the isolation boundary, D1; defined in M2) | failed | `PARSE_TIMEOUT`: yes |

**Warnings (M2.4-T1).** `normalize.KNOWN_WARNINGS` is the closed set of warning codes:
`PDF_UNMAPPED_GLYPHS`, `DOCX_TRACKED_CHANGES`, `DOCX_TEXTBOX_IGNORED`,
`DOCX_HEADER_FOOTER_OMITTED`, `DOCX_NOTES_OMITTED`, `DOCX_COMMENTS_OMITTED` and
`TXT_LEGACY_ENCODING_GUESSED`.
- `normalize_document` sorts and de-duplicates the parser's warnings. A code outside the set is a
  programming error (`ValueError`, which propagates).
- When normalization ends in `NO_TEXT`, the same tuple travels on `NoExtractableText.warnings`
  (one shared mechanism for PDF, DOCX and TXT, resolving F-3 and D-5), and `ingest_file` copies
  it to `IngestionResult.warnings`. Warnings are never derived from exception messages or text.
- The `NoExtractableText` constructor does not itself check codes against the set. Only the
  normalizer creates it with warnings.
- Pickling keeps `code`, `status`, `retryable`, `warnings` and `str()` (tested).

The `safe_message` is a fixed English sentence per code, optionally with numbers (for example
"PDF has 2,345 pages; limit is 2,000"). It never contains document text, library or OS exception
strings, file names or paths. Library exceptions are caught and replaced with `raise … from None`,
so their text is not kept as the exception cause either. Paths are carried only in the
`IngestionResult` fields.

---

## 6. Filesystem security design

### 6.1 Approved roots

- These are already validated in `config.py`: absolute path, no `\\` or `//` prefix, and the
  `directory_id` pattern. Since Gate A, configuring a root also requires the API token.
- `PathGuard` canonicalizes each root once with `os.path.realpath(strict=True)`. The **root itself
  may be a link or junction**, for example a redirected Documents folder, because the owner chose
  it. Nothing *inside* the root may be a link.

**Trusted inputs for protected locations.** `ProtectedLocations` is built by the application at
startup and passed explicitly to `PathGuard`. `PathGuard` never discovers these locations itself,
and they never come from an API request:

| Location | Source (trusted) |
|---|---|
| `data_dir` | `Settings.data_dir` from the owner's `.env`, made absolute against the process working directory at startup |
| `repository_root` | `Path(localmind.__file__).resolve().parents[2]` **only if** that directory contains `pyproject.toml` (a source checkout); otherwise `None` |
| `python_prefix` | `sys.prefix` (the active venv or interpreter installation) |

Each location is canonicalized with `realpath(strict=False)`, since `data_dir` may not exist yet.
If any location cannot be canonicalized, construction fails with `ROOT_REJECTED` for every root
(fail closed).

**Root acceptance (D6).** At construction, a root is rejected with `RootRejected(ROOT_REJECTED)`
when any check below fails, or when the check itself cannot be performed. The configuration error
names the `directory_id` and the check, never the path.
1. `realpath(strict=True)` succeeds. The final form is `X:\…` after the `\\?\` prefix is stripped.
   Any other form (UNC, `\\?\UNC\…`, `\\?\Volume{GUID}\…`, device paths) is rejected.
2. `os.stat(canonical)`:
   - it is a directory without reparse, offline or recall attributes;
   - `st_dev != 0` and `st_ino != 0`. A zero value means the file ID is unavailable, which is
     rejected.
3. It is not a drive root (`X:\`). `GetVolumePathNameW(canonical)` must equal the drive root, so a
   root that is itself, or sits inside, a mounted volume folder is rejected.
4. `GetDriveTypeW("X:\\")` is `DRIVE_FIXED` or `DRIVE_REMOVABLE`. Rejected: `DRIVE_REMOTE`
   (mapped network drives, and `subst` drives backed by a share), `DRIVE_CDROM`, `DRIVE_RAMDISK`,
   `DRIVE_UNKNOWN` and `DRIVE_NO_ROOT_DIR`.
5. `GetVolumeInformationW` reports the filesystem `NTFS` or `ReFS`.
   - FAT32 and exFAT are rejected: they have no stable file IDs, no link counts and no ADS
     semantics, so checks §6.3 step 4 and D3 cannot be enforced.
   - Accepting them would need a new owner decision. This is not a silent fallback.
6. It does not overlap a protected location: it is not equal to one, inside one, or containing one.
7. It does not overlap another approved root (equal, inside or containing).

**Comparison rules.** Paths are compared by components, never by string prefix, so `D:\Docs`
never matches `D:\Docs2`. There are two rules, chosen so that every ambiguity resolves toward
rejection:
- **Granting access** (is a file inside a root?) uses an **ordinal, case-sensitive** comparison of
  OS-produced final forms. Both sides come from the filesystem in on-disk case, so a legitimate
  file always matches exactly. Anything else, including case or 8.3 aliases, is rejected.
- **Refusing configuration** (overlap with protected locations or other roots, checks 6–7) uses a
  **case-insensitive** comparison: `str.casefold` on each component, after NFC. A false match only
  refuses a root, which is the safe direction.

No other path comparison in M2 uses `normcase`.

**Root identity and re-verification.** `ApprovedRoot.identity` records
`(volume_serial, file_id, drive_type, filesystem)` at construction.

`verify_root()` runs before every `discover()`, after every `discover()`, and at the start of every
`open_validated()`. It re-runs checks 1, 2, 4 and 5 on the configured path:
- the path no longer exists or cannot be stat'ed: `ROOT_UNAVAILABLE`;
- a `PermissionError` on the root: `ROOT_UNAVAILABLE`;
- a different canonical form, `st_dev`, `st_ino`, drive type or filesystem: `ROOT_CHANGED`;
- any API failure during re-verification: `ROOT_UNAVAILABLE` (fail closed).

These catch a removed USB disk, a reassigned drive letter, a folder replaced by another folder of
the same name, and a junction root re-pointed elsewhere. All of them are job-level failures (§11).

**Fail-closed rule.** When a check *itself* fails, the result is always a rejection, never "not
applicable". Examples: a ctypes call failing, an attribute that cannot be read, an unknown drive or
filesystem type, or a final path in an unexpected form. For roots the result is `ROOT_*`; for files
it is `PathRejected` and nothing is read.

### 6.2 Lexical policy (`check_relative`, no filesystem access)

Applied to the `rel_path` from discovery and to every component of it:

| Reject | Examples | Code |
|---|---|---|
| Empty, absolute or drive-relative paths | `""`, `/x`, `C:\x`, `C:x` | `INVALID_PATH` |
| UNC and device namespaces, even if they appear after joining | `\\server\share`, `//srv/x`, `\\?\C:\`, `\\.\PhysicalDrive0`, `\??\`, `GLOBALROOT` | `UNC_OR_DEVICE_PATH` |
| Traversal | `..`, `.` components, `a/../b` | `OUTSIDE_ROOT` |
| A `:` anywhere (NTFS ADS, drive letters) | `a.txt:secret`, `a.txt::$DATA` | `ALTERNATE_DATA_STREAM` |
| DOS device names, with or without extension, any case | `CON`, `nul.txt`, `COM1`, `LPT9`, `AUX`, `PRN`, `CONIN$`, `CONOUT$`, also `COM¹`-`³` | `RESERVED_NAME` |
| Trailing dot or space in a component (Win32 strips them, which creates aliases) | `secret.txt.`, `dir /x` | `INVALID_PATH` |
| NUL, control characters (< 0x20), `<>"\|?*`, a component over 255 characters, a full path over 32,767 characters | — | `INVALID_PATH` |
| Backslashes | `a\b` (rel_path uses `/` only) | `INVALID_PATH` |
| Dot-names or temporary names (D10) in **any** component, directory or file | `.git/x.txt`, `notes/.env.txt`, `~$report.docx`, `a/Thumbs.db` | `EXCLUDED_NAME` |

**Check order in `open_validated` (implemented).** The first failing check decides the code:
1. lexical policy (this table): `PathRejected`;
2. `verify_root`: `RootRejected`, job-level, propagates out of `ingest_file`;
3. component walk (§6.3 step 1): `NOT_FOUND`, `PERMISSION_DENIED`, `LINK_OR_REPARSE_POINT`,
   `EXCLUDED_NAME`, `NOT_REGULAR_FILE`;
4. extension: `UNSUPPORTED_TYPE`;
5. open and handle checks (§6.3 steps 3–4): `NOT_REGULAR_FILE`, `HARD_LINK`, `FILE_TOO_LARGE`
   (guard limit), attribute codes, final-path codes, `FILE_CHANGED`.

So a missing file with an unsupported extension (`x.xyz`) gives `NOT_FOUND`, not
`UNSUPPORTED_TYPE`. `ingest_file` then adds the per-call size check (§5.6).

8.3 short names such as `PROGRA~1` are not rejected lexically. They are neutralized by the
final-path comparison in §6.3, which reports long names and must match the requested spelling
exactly. Hidden and system *attributes* cannot be seen lexically. §6.3 step 1 checks them on every
component.

### 6.3 Read-time validation (`open_validated`)

1. **Component walk.** Run `os.lstat` on every component from the canonical root down to the file.
   Reject `LINK_OR_REPARSE_POINT` if any component has `stat.FILE_ATTRIBUTE_REPARSE_POINT`
   (Windows) or `S_ISLNK` (POSIX). This covers symlinks, junctions, mount points, OneDrive/cloud
   placeholders and dedup stubs. Any component that is not a directory, or a final entry that is
   not a regular file, is `NOT_REGULAR_FILE`. Any component with `FILE_ATTRIBUTE_HIDDEN` or
   `FILE_ATTRIBUTE_SYSTEM` is `EXCLUDED_NAME` (D10). This is the same predicate discovery uses.
   - A missing component is `NOT_FOUND`; a `PermissionError` is `PERMISSION_DENIED`.
   - Any other `OSError` is `NOT_REGULAR_FILE`. The OS message is discarded.
2. **Offline and cloud check.** Reject `CLOUD_PLACEHOLDER` for `FILE_ATTRIBUTE_OFFLINE` (0x1000),
   `RECALL_ON_OPEN` (0x40000) or `RECALL_ON_DATA_ACCESS` (0x400000). Reading such a file would make
   the sync client download it, which conflicts with the "no network at runtime" NFR.
3. **Open.** Use `os.open(path, O_RDONLY | O_BINARY | O_NOINHERIT)`. There is no write or delete
   access, and the handle is not inherited by child processes.
4. **Handle checks.** The metadata that decides acceptance is taken from **the same open handle**
   that will be read, never from a separate path lookup:
   - `os.fstat(fd)` gives `st_mode`, `st_nlink`, `st_size`, `st_mtime_ns`, `st_dev`, `st_ino` and,
     on Windows, `st_file_attributes`. All of these come from `GetFileInformationByHandle` on that
     handle.
   - Rules:
     - `S_ISREG`, otherwise `NOT_REGULAR_FILE`;
     - `st_nlink == 1`, otherwise `HARD_LINK` (D3, approved);
     - `st_size ≤ max_file_bytes`, otherwise `FILE_TOO_LARGE`;
     - no reparse, offline or recall attribute bits;
     - `(st_dev, st_ino)` equal to the identity from the step-1 `lstat` of the final component,
       otherwise `FILE_CHANGED`.
   - `GetFinalPathNameByHandleW(handle, FILE_NAME_NORMALIZED | VOLUME_NAME_DOS)` through `ctypes`
     (stdlib only, in `_winfs.py`):
     - the result must be `\\?\X:\…`, which is then stripped to `X:\…`;
     - any other form, including `\\?\UNC\`, a volume GUID path or a call failure, is
       `OUTSIDE_ROOT` (fail closed);
     - the stripped path must lie within the root by the ordinal component comparison in §6.1;
     - every component below the root must equal the requested `rel_path` components
       **ordinally and without normalization**: `rel_path` is the exact on-disk spelling (§6.5).
       This catches 8.3 aliases, case aliases and NFC/NFD aliases.
   - On POSIX, the fallback is `os.readlink(f"/proc/self/fd/{fd}")` where available. Otherwise the
     component walk is repeated after the open and `(st_dev, st_ino)` is compared. This path is
     CI-only; production is Windows.
5. **Bounded read.**
   - `read_all()` reads in fixed blocks (1 MiB) until EOF or until `expected + 1` bytes have been
     received, where `expected` is the handle's `st_size`, itself already ≤ `max_file_bytes`.
     Memory is bounded by the limit, not by what the file claims.
   - The **actual** byte count must equal `expected`:
     - fewer bytes means the file was truncated during the read: `FILE_CHANGED`;
     - one extra byte means the file grew: `FILE_CHANGED`, and reading stops.
   - A second `os.fstat(fd)` on the same handle must still match `st_size`, `st_mtime_ns`,
     `st_dev` and `st_ino`.
   - The SHA-256 is computed incrementally over exactly the bytes returned, and those same bytes
     are passed to the parser.
6. The handle is closed by `ValidatedFile.close()` / `__exit__`; `read_all()` also closes it when
   it raises `FILE_CHANGED`. `ingest_file` closes it before parsing. Parsers get `bytes` and never
   touch the filesystem.

### 6.4 TOCTOU: what this design does and does not guarantee

**What it does.** It gives no guarantee of complete containment. Validation is anchored to the
open handle. The bytes that are hashed and parsed
come from an object whose type, link count, size, identity and OS-reported final path were checked
on that same handle. This **reduces** the path-substitution risk: replacing a component with a
link or junction between the lexical check and the open is detected after the fact, and the read
is refused.

**What it does not do.** This is **not** a filesystem sandbox, and it does not prove that only
approved data can ever be read. In particular:
- **The check happens after the open.** The `os.open` itself follows reparse points. A swapped
  junction is therefore opened, which can touch the target, for example triggering a cloud
  recall or a network access. It is then rejected before reading, so the risk is the open
  itself, not the content. Avoiding even the open needs `FILE_FLAG_OPEN_REPARSE_POINT`, which is
  deferred (D4, §16).

  **Open-time side effects that remain possible** when a component is swapped concurrently:
  - a cloud-sync recall (download);
  - an SMB connection if a symlink points to a UNC target, which may send the user's NTLM
    credentials to that host;
  - opening a device or a named pipe, if one is reachable through the swapped link.

  Each of these happens before the handle checks reject the file. They require a concurrent
  attacker with write access inside the root, and are reassessed under D4 before real documents
  are ingested.
- **Final paths can be unreliable.** `GetFinalPathNameByHandleW` reports what the filesystem
  stack returns. Filter drivers, some virtual and cloud filesystems, and paths without a drive
  letter can return unexpected forms. These are rejected (fail closed), so such files are not
  indexed. The check is only as reliable as the filesystem stack.
- **Writes are not blocked.** `os.open` shares the file for read *and* write with other processes,
  so content can change during the read.
  - The size, mtime and identity re-check catches most changes.
  - A rewrite that keeps the same size within the mtime granularity is **not** detected.
  - The hash still matches the bytes parsed, so the index stays self-consistent, but it may not
    match the file as it was before or after.
- **Discovery vs. read.** Discovery output is advisory, and everything is re-validated at read
  time. A file replaced in between is either rejected or read from its new location inside the
  root.
- **Hard links** are refused by count, not by locating the other names (D3). A link created after
  the check is not detected for that read.
- **Parsers are not sandboxed by this design.** Memory and CPU limits rely on input limits and on
  the isolation boundary of D1 (§10). That boundary is a timeout, not a sandbox.

**Precondition for the residual races:** write access to the approved directory by another
process, which means the owner or malware already running as the owner. This is outside the
threat model, but the limitations above must be stated in user-facing documentation and must not
be described as "sandboxed".

### 6.5 Hard links, ADS and Windows specifics

- **Hard links** have no "target": both names are the same file, so containment cannot be proven.
  The default policy rejects `st_nlink > 1`, as the frontend static server already does.
  A hard link can only be created on the same volume by someone who can read the original.
- **ADS:** the `:` ban in the lexical policy is enough. Discovery never enumerates streams.
  `GetFinalPathNameByHandleW` never returns a stream name for the default stream.
- **Case:** access is granted only by the ordinal comparison of OS-produced forms (§6.1). Names that
  differ only by case can coexist in case-sensitive directories (WSL). They have different
  `path_key`s, so both are kept, each as its own document.
- **Unicode filenames (R1).** Physical paths and identities are separate.
  - `rel_path` is the **exact spelling returned by the filesystem**: the code points from
    `scandir`, with `/` separators. It is the only form used to open files and to compare against
    the handle's final path. It is never normalized, so a file whose name is stored as NFD
    (common for files copied from macOS) is opened by its real name.
  - `path_key = unicodedata.normalize("NFC", rel_path)` is the **logical identity**. It is used for
    chunk ids (§8.4), for M3's uniqueness of documents and for sorting. It is never used to open a
    file.
  - **Collision rule.** Two or more entries under one root that have different `rel_path`s but the
    same `path_key` (for example `Hợp đồng.txt` stored once as NFC and once as NFD) form a
    collision group. *All* members of the group are excluded with
    `NORMALIZED_NAME_COLLISION`, counted in `skipped`, and the report stays `complete`.
    - Excluding every member avoids picking one by enumeration order, which would be
      nondeterministic.
    - The rule applies equally to directory names: every file below colliding directories is
      excluded.
    - `open_validated` on a member of a collision group is not prevented by itself; M3 only
      opens paths that come from discovery.
- **Vietnamese paths** such as `Tài liệu/ghi chú.txt` need no special handling: NTFS stores UTF-16,
  and Python's wide-character APIs are used throughout.
- **Diagnostic identity (`path_ref`, M2.4-T3 hotfix).**
  `path_key, path_ref = _path_identifiers(directory_id, rel_path)` computes
  `path_ref = "p_" + sha256((directory_id + "\x1f" + path_key).encode("utf-8", "surrogatepass")).hexdigest()[:16]`.
  - For every valid Unicode path the bytes hashed are identical to strict UTF-8, so existing
    identities are unchanged. Tests pin ASCII, Vietnamese NFC and NFD, and astral examples.
  - `surrogatepass` only matters for a `rel_path` containing unpaired surrogates. Such a path is
    still `INVALID_PATH` by the lexical policy, **before any filesystem access** (tested with the
    filesystem calls patched to fail). It now receives a deterministic diagnostic `path_ref`
    instead of crashing with `UnicodeEncodeError`.
  - `path_ref` is a diagnostic and log identifier only. It authorizes nothing: access is decided
    solely by §6.2–§6.3 on the exact `rel_path`.
  - `errors="ignore"` or `"replace"` are not used, because they would make distinct invalid paths
    collide.

---

## 7. Parsing design

Shared rules:
- Parsers are pure functions `parse(data: bytes, limits) -> RawDocument`. A `RawDocument` is a list
  of `(kind, page, heading_level, text)` blocks.
- `normalize.py` then produces `ParsedDocument`. It applies these steps **to each block
  separately**:
  1. lone surrogates (U+D800–U+DFFF) become U+FFFD, so UTF-8 encoding for hashing can never fail;
  2. `\r\n` and `\r` become `\n`, and U+2028/U+2029 become `\n`;
  3. remove C0/C1 controls except `\n` and `\t`, remove U+FEFF, remove soft hyphen U+00AD, and map
     U+00A0 to a space;
  4. Unicode **NFC**, applied *after* the removals, because removing a character can bring a base
     letter and a combining mark together;
  5. strip trailing whitespace on each line;
  6. collapse runs of three or more `\n` into two;
  7. strip the block; drop it if it is empty.

  Blocks are then joined with `"\n\n"`, and the spans are assigned during the join (§5.4). Every
  step is linear-time, and the whole function is idempotent.
- **No text (all types).** A document is `NO_TEXT` when its normalized text contains **no letter
  or digit**: no code point of Unicode category `L*` or `N*`. U+FFFD and Private Use (`Co`) code
  points do not count.
  - A short but real document, such as a one-page PDF reading "OK", is `parsed`. Length alone
    never decides.
  - A PDF whose only text is unmapped glyphs is `NO_TEXT` with the warning
    `PDF_UNMAPPED_GLYPHS`.
- **Logging (R7).** Parsers log nothing themselves.
  - **pypdf logging is silenced process-wide (F-5).** pypdf's warnings could quote document
    fragments, so the parser records warning *codes* instead.
    - pypdf logs through child loggers (`pypdf._reader`, `pypdf._page`, …), so a filter on the
      parent logger would not stop them.
    - Importing `parsers/pdf.py` therefore sets the `pypdf` logger to `propagate = False` and level
      `CRITICAL + 1`, and attaches exactly one `NullHandler`. Every child logger inherits the
      level.
    - **The setting is process-wide and permanent** once the module is imported. Any other code in
      the same process loses all pypdf log output, including a future parser, a diagnostic tool,
      and the API process if it imports the parser.
    - It is not toggled per call, so concurrent ingestion threads see one consistent
      configuration, with no race.
    - A future integration that needs pypdf diagnostics must run in a separate process. It must
      never re-enable the logger inside the ingestion process.
    - Tests assert that no `pypdf*` record reaches a handler and that stderr stays empty.
  - Exceptions from parser libraries are caught, mapped to a code and re-raised `from None`.
    Only the exception class name may be logged, at `DEBUG`.
- **No OCR.** Images are ignored. No parser executes embedded content, follows external
  references or reaches the network.

### 7.1 PDF (`pypdf`)

- **Scoped configuration (P-2, approved; verified on pypdf 7.2.0).** All pypdf work for one
  document, from `PdfReader(...)` construction through the last `extract_text()`, runs inside
  `pypdf.apply_configuration(PDF_PYPDF_CONFIGURATION)`:
  - `PDF_PYPDF_CONFIGURATION = pypdf.Configuration(jbig2dec_binary=None, disable_legacy_handling=True)`.
    Passing `jbig2dec_binary=None` explicitly also skips the default factory, which searches for a
    `jbig2dec` executable. With `None`, pypdf never starts the external JBIG2 decoder.
  - `apply_configuration` sets a `ContextVar` and resets it on exit. It therefore applies to the
    current thread or task only, and must wrap reader construction (pypdf parses the xref and runs
    the empty-password check inside `__init__`) **and** every lazy page access. Under D1 it is
    entered inside the worker process.
  - `disable_legacy_handling=True` stops deprecated module constants (for example
    `pypdf.filters.ZLIB_MAX_OUTPUT_LENGTH`) from overriding the scoped values. Upstream marks this
    flag as temporary, so it is re-verified on every pypdf bump.
  - No other value is overridden: the approved parser limits (§5.1, §10) stay the outer bounds and
    pypdf's built-in defaults stay in force (§9.1 lists them).
- `PdfReader(BytesIO(data), strict=False)` inside that scope.
- **Encryption (P-1, approved).** Encryption is decided by an explicit policy, independent of
  which optional AES provider (`cryptography`, `pycryptodome`) happens to be installed:
  1. `PdfReader.__init__` already reads `/Encrypt` and verifies the empty password `b""`
     (verified in pypdf 7.2.0 `_handle_encryption`). For AES revisions this can call an AES
     primitive, so construction can raise `DependencyError` when no provider exists. `DependencyError`
     from construction gives `ENCRYPTED_UNSUPPORTED`. Other construction errors follow the error rule
     below. A library `NotImplementedError` gives `CORRUPT_DOCUMENT` (F-2).
  2. If `reader.is_encrypted`, the **parsed** `/Encrypt` dictionary (`reader.trailer["/Encrypt"]`,
     a pypdf object, never a regex over raw bytes) is classified **before any page is touched**.
     Only the supported RC4 subset continues:

     | `/Filter` | `/SubFilter` | `/V` | `/R` | `/Length` (bits) | Scheme |
     |---|---|---|---|---|---|
     | `/Standard` | absent | 1 | 2 | absent or 40 | RC4-40 |
     | `/Standard` | absent | 2 | 3 | integer 40-128, multiple of 8 | RC4 40-128 |

     Everything else gives `ENCRYPTED_UNSUPPORTED`, even when pypdf already decrypted it during
     construction because an AES provider was present. This covers `/V 4` with any crypt filter, whether
     `/CFM /AESV2`, `/V2` (RC4) or `/None`; `/V 5` (`/AESV3`, R5/R6); public-key handlers such as
     `/Adobe.PubSec`; unknown or malformed values. `/V 4` is **not** treated as AES: a `/V 4`
     document whose crypt filters all use `/CFM /V2` is RC4 but stays outside the subset until a
     synthetic fixture verifies it.
  3. Inside the subset, `reader.decrypt("")` returns a `pypdf.PasswordType`. `NOT_DECRYPTED` gives
     `ENCRYPTED`, while `USER_PASSWORD` and `OWNER_PASSWORD` continue. Verified: RC4-40 and RC4-128
     with an empty user password return `USER_PASSWORD`, and with a non-empty user password return
     `NOT_DECRYPTED`. pypdf's RC4 fallback is pure Python, so the subset's output does not depend
     on an optional provider being installed.
  4. `FileNotDecryptedError` raised later (a subclass of `PdfReadError`) gives `ENCRYPTED`. It is
     matched before the generic `PdfReadError` rule.

  **Implementation (M2.3c, hardened by F-1 and F-2).** Step 2 runs *before* pypdf's own
  empty-password verification.
  - `_PolicyPdfReader` overrides pypdf 7.2.0's private hook
    `PdfReader._handle_encryption(self, password)`. It classifies the parsed `/Encrypt`
    dictionary there and raises the private signal `_UnsupportedEncryption`.
  - On the supported and tested initialization path (pypdf 7.2.0, with the hook honoured), no AES
    operation is performed for a rejected document. This is verified by instrumenting `CryptAES`
    and the `aes_*` functions in `pypdf._encryption`. This is **not** an unconditional guarantee
    against every possible hook failure.

  Because the hook is private, three fail-closed controls back it:
  - **At import:** `_check_hook_compatibility` requires the hook, with signature
    `(self, password)`, and a `self._handle_encryption(` call in `PdfReader.__init__`. Otherwise the
    module raises `ImportError` and no PDF is parsed. This also fails closed where the pypdf
    source is unavailable.
  - **Invocation proof:** the hook sets `_localmind_encryption_checked` only after it has accepted
    the dictionary.
  - **After construction:** still inside the configuration scope, and before `decrypt` or any page
    access, the public `reader.trailer["/Encrypt"]` is classified again and the flag is required.
    Otherwise the result is `ENCRYPTED_UNSUPPORTED`.
    - This post-check alone cannot stop decryption attempts made inside `__init__`. The
      pre-decryption guarantee comes from the hook.
    - The post-check makes a bypass fail closed. A simulated bypass rejects AES *and* the
      supported RC4 subset.

  Library `NotImplementedError` is no longer a policy signal: it gives `CORRUPT_DOCUMENT` at every
  stage. pypdf's own `NotImplementedError` for non-`/Standard` handlers is pre-empted by the hook.
  **Bounded security contract (approved at M2.3c integration):**
  - Unsupported encryption never produces a successful extraction result.
  - No AES operation is permitted on the supported and tested initialization path.
  - The post-construction check does **not** guarantee that AES operations cannot occur if the
    private hook is bypassed. It guarantees only that such a document is rejected.
  - Any pypdf upgrade requires renewed security verification. This means re-running the
    encryption matrix with and without an AES provider, the AES instrumentation test, the hook
    compatibility check and the bypass regression test.

  `cryptography` 51.0.1 and `cffi` 2.1.1 are present in the owner's `.venv` but are **not** project
  dependencies and are not removed (D2 as amended). The policy above makes the outcome identical
  with and without them.
- **Pages.** `len(reader.pages) > max_pdf_pages` gives `TOO_MANY_PAGES` before any extraction.
  Each page's `extract_text()` (plain mode) produces one `page` block with the 1-based physical
  page number. Page labels are not used in M2.
- **Limits.**
  - The running total of extracted text above `max_document_chars` gives `TOO_MUCH_TEXT`.
    Extraction stops early.
  - pypdf's resource guards (`pypdf.Configuration`, defaults verified on 7.2.0 and listed in §9.1)
    stay at their defaults. Examples are `zlib_maximum_output_length` and
    `lzw_maximum_output_length` (75,000,000 bytes each) and
    `stream_decoding_work_maximum_length` (300,000,000). Exceeding one raises `LimitReachedError`.
    These are **per-structure guards, not a hard memory limit**: a valid 50 MiB input can still
    allocate several hundred MiB. The hard bound remains the D1 worker boundary (§10).
  - Pathological content streams, meaning CPU-time bombs, are bounded only by the per-file timeout
    in the isolation worker (§10, *D1*).
- **No text.** The shared rule above gives `NO_TEXT`, which becomes the `no_text` status
  (FR-IDX-9). Pages without letters or digits are listed in `empty_pages` (partially scanned PDF),
  and a document with at least one letter or digit elsewhere is still `parsed`.
- **Vietnamese.** Extraction quality depends on the PDF's ToUnicode maps. If more than 5 % of the
  extracted characters are U+FFFD or in the Private Use Area, the warning `PDF_UNMAPPED_GLYPHS` is
  added. The document is not rejected, but the UI can show the warning in M3.
- **Errors.** The checks run in this order. The original message is always discarded; only the
  class name may be logged at `DEBUG`.
  0. The policy signal `_UnsupportedEncryption` gives `ENCRYPTED_UNSUPPORTED`.
  1. `pypdf.errors.DependencyError` is **not** a `PyPdfError` subclass (verified on 7.2.0) and is
     never left to propagate. **F-4 (implemented, M2.4-T1):** it is classified by the module of
     the innermost traceback frame, wherever it is raised (initialization or extraction):
     - `pypdf._crypt_providers*` (AES without a provider) → `ENCRYPTED_UNSUPPORTED`;
     - anything else, including `pypdf.filters` (Brotli without `brotli`, JBIG2 without
       `jbig2dec`) and unknown origins → `CORRUPT_DOCUMENT`.

     Only the module name is read from the traceback, never the message, and the reference is
     dropped immediately. An import-time check requires `pypdf._crypt_providers` to exist.
     *Semantic limitation (accepted):* a valid PDF that needs an unavailable decoder is reported
     as `CORRUPT_DOCUMENT`, which overstates the cause; no new `ErrorCode` was added. A Brotli
     xref stream reaches the parser already wrapped in `PdfReadError`. The classification
     depends on pypdf's internal module layout and must be re-verified on every pypdf upgrade.
     If the layout changes, AES is still rejected, as `CORRUPT_DOCUMENT`.
  2. `FileNotDecryptedError` gives `ENCRYPTED`.
  3. The following, raised during open or extraction, give `CORRUPT_DOCUMENT`: any other
     `pypdf.errors.PyPdfError`, which includes `PdfReadError`, `PdfStreamError` and
     `LimitReachedError`; and `NotImplementedError`, `ValueError` (including `UnicodeError`),
     `KeyError`, `IndexError`, `TypeError`, `AttributeError`, `AssertionError`,
     `RecursionError`, `zlib.error`, `struct.error` or `OverflowError`.
- **Ignored:** JavaScript, attachments, forms, annotations, outlines and XMP. Annotations could be
  added later behind a decision.
- **Extraction limitations (accepted for M2, documented for users):**
  - **Reading order** follows the content stream, so multi-column layouts may interleave, and
    rotated or absolutely positioned text may appear out of order.
  - **Tables** become plain text without cell structure.
  - **Hyphenation** at line ends is kept; ligatures depend on font maps.
  - **Running headers, footers and page numbers** are extracted on every page and become part of
    the chunks.
  - **Legacy Vietnamese fonts** (VNI-, TCVN3/.Vn-, VISCII-encoded) without correct ToUnicode maps
    extract as mojibake that looks valid. This is *not* detected by the U+FFFD/PUA heuristic.
  - **No OCR:** image-only pages produce no text.
  - **Version sensitivity:** text output can change between pypdf versions, so the pypdf version is
    part of the pipeline fingerprint (§8.4).

### 7.2 DOCX (`python-docx`, with a zip pre-check)

1. Magic `D0 CF 11 E0` (an OLE container: a legacy `.doc` renamed to `.docx`, or a
   **password-protected DOCX**, which Office stores as encrypted OLE) gives
   `LEGACY_OR_ENCRYPTED_OFFICE`.
2. `zipfile.ZipFile(BytesIO(data))` pre-check. These are **input guards on ZIP metadata, not
   resource isolation**.
   - `zipfile` stops a member's output at its declared `file_size`, so the declared sizes bound
     what the decompressor produces.
   - They do **not** bound the memory used by python-docx and lxml to build objects from that XML,
     the CPU time to parse it, or what happens after decompression. Those remain the job of the
     input-size limits and the D1 boundary.

   The pre-check fails with `ZIP_LIMIT` or `CORRUPT_DOCUMENT` when:
   - the member count is above `max_docx_entries`;
   - the sum of `file_size` is above `max_docx_uncompressed_bytes`;
   - for any member over 1 MiB, `file_size / max(compress_size, 1)` is above `max_docx_ratio`;
   - `word/document.xml` is missing;
   - a member is encrypted (flag bit 0);
   - a member name is absolute or contains `..` (defence in depth; nothing is extracted to disk).
3. `docx.Document(BytesIO(data))`. python-docx parses XML with lxml
   `XMLParser(resolve_entities=False)`, so entities are not expanded (XXE). libxml2's
   entity-amplification protection and `huge_tree=False` bound XML bombs. External relationships
   such as linked images, `altChunk` and remote templates are never fetched.
   **Verified on python-docx 1.2.0 with lxml 6.2.1 and libxml2 2.11.9 (M2.3a):**
   - the parser is `etree.XMLParser(remove_blank_text=True, resolve_entities=False)`;
   - an entity with a malformed replacement text raises `XMLSyntaxError`, which gives
     `CORRUPT_DOCUMENT`, with no crash;
   - nested internal entities (amplification) and a `SYSTEM` entity pointing to a local file are
     left unsubstituted;
   - the package reader skips relationships whose `TargetMode` is `External`.
4. **Block order.** The parser walks the lxml elements itself (approved P-4 traversal policy).
   python-docx's `iter_inner_content()` uses only `./w:p | ./w:tbl`, and `Paragraph.text` uses only
   direct `w:r | w:hyperlink` children. Verified: a paragraph containing `w:ins`, a `w:ins` nested in
   `w:hyperlink` and a `w:sdt` yields only the plain run's text, and a body-level `w:sdt` paragraph
   is skipped.
   - **Block level** (`w:body`, `w:tc`, `w:sdtContent`): `w:p` and `w:tbl` become blocks;
     `w:sdt` (via `w:sdtContent`) and `w:customXml` are descended in place; other elements
     (`w:sectPr`, bookmarks and similar) are ignored.
   - **Inline level** (inside `w:p`): `w:r` contributes its run text (python-docx `CT_R.text`
     semantics: `w:t`, `w:tab`, `w:br`, `w:cr`). `w:hyperlink`, `w:ins`, `w:moveTo`, `w:smartTag`,
     `w:customXml`, `w:fldSimple` and `w:sdt`/`w:sdtContent` are descended in document order.
     `w:del` and `w:moveFrom` are skipped entirely, and `w:delText` is never read.
   - **Content controls:** a content control's content is included like ordinary text, without a
     warning. A control showing placeholder text (`w:sdtPr/w:showingPlcHdr`) is skipped, because
     that text is template prompt text rather than document content.
   - **Bounds:** the walk is iterative. Container nesting deeper than 64 levels gives
     `CORRUPT_DOCUMENT`.
   - Every element and attribute is read from the already-parsed tree. Nothing is fetched.

   Each block then maps as follows, in document order:
   - each paragraph becomes `paragraph`, or `heading` with its level for styles "Heading 1-9" and
     "Title";
   - each table becomes one `table` block, with cells in row-major order joined by `" | "`, rows
     joined by `"\n"`, nested tables flattened in place, and merged cells de-duplicated by cell
     identity.
5. **Not extracted in M2** (each adds a warning code when detected):
   - headers and footers (D5, decided: not extracted in M2). If any header or footer part contains
     text, the warning `DOCX_HEADER_FOOTER_OMITTED` is recorded. **Detection is read-only (P-3):**
     iterate `document.part.package.iter_parts()` and select parts whose `content_type` is
     `CT.WML_HEADER` or `CT.WML_FOOTER`, then test `.//w:t` text. The parser must **never** access
     `Section.header`, `.footer`, `.first_page_header`, `.even_page_header` or their footer
     equivalents. Verified: accessing `first_page_header` added a part (14 → 15 parts), while the
     package scan left the part list unchanged;
   - footnotes and endnotes;
   - comments;
   - text boxes (`w:txbxContent`, `DOCX_TEXTBOX_IGNORED`);
   - tracked deletions.

   **Tracked insertions are included**, matching the text with changes accepted (P-4).
   - **Verified in M2.3a:** python-docx 1.2.0 *omits* runs inside `w:ins`. The traversal in item 4
     therefore adds them (and `w:moveTo`) in document order, and excludes `w:del` and `w:moveFrom`.
   - Whenever `w:ins`, `w:del`, `w:moveFrom` or `w:moveTo` is present in the body, the warning
     `DOCX_TRACKED_CHANGES` is recorded.
   - Not handled in M2: paragraph-mark revisions (`w:pPr/w:rPr/w:ins|w:del`, which merge or split
     paragraphs), formatting revisions (`w:rPrChange`) and table-row revisions (`w:trPr/w:ins|w:del`).
     Their runs are still read by the rules above, so a deleted table row's text may remain.
6. DOCX has no pages, so `page = None`. Citations use `heading_path` plus a chunk excerpt.
   Total text without any non-whitespace character gives `NO_TEXT`.
7. **Extraction limitations (accepted for M2):**
   - automatic list numbering and bullets (`1.`, `a)`) are *not* rendered by python-docx, so
     numbered clauses lose their numbers;
   - field results such as TOC, cross-references and dates are taken as the last cached text;
   - equations (OMML), charts, SmartArt, embedded objects and images give no text;
   - content controls and smart tags follow the item 4 traversal, and placeholder text is skipped;
   - text-box content, headers, footers, notes and comments are excluded (see item 5);
   - page numbers do not exist in the format.

### 7.2.1 Approved DOCX decisions A1–A9 (M2.3d-1)

The M2.3d-1 implementation is `parsers/docx.py`, `DOCX_PARSER_VERSION = "docx-1"`.

**Preflight (A1, A2, A8).** All checks run before `docx.Document` is called, and the first
failure wins, in this order:
1. `len(data) > max_file_bytes` gives `FILE_TOO_LARGE`.
2. OLE magic gives `LEGACY_OR_ENCRYPTED_OFFICE`.
3. An unreadable ZIP gives `CORRUPT_DOCUMENT`.
4. `ZIP_LIMIT`, checked in this order: member count, then the sum of declared sizes, then the
   per-member ratio for members over 1 MiB.
5. **Every** member name is checked against `ZipInfo.orig_filename`, so neither Python's `\`
   rewriting nor its NUL truncation can hide anything. The following give `CORRUPT_DOCUMENT`,
   and are never normalized and accepted:
   - an empty name, control characters or NUL, or `\`;
   - a leading `/`, or a drive prefix;
   - empty, `.` or `..` segments;
   - case-insensitive duplicates (OPC part names are case-insensitive).
6. An encrypted member (flag bit 0) gives `CORRUPT_DOCUMENT`.
> **Superseded in M2.3d-2:** steps 7–8 below were replaced by the package-wide preflight in
> §7.2.2. They are kept here as the M2.3d-1 record.

7. A missing `word/document.xml` or `[Content_Types].xml` gives `CORRUPT_DOCUMENT`.
8. The content type of `/word/document.xml` is read from `[Content_Types].xml` with a **local**
   lxml parser (`resolve_entities=False`, `no_network=True`, `load_dtd=False`,
   `huge_tree=False`); no global parser setting is changed. A matching `Override` wins over the
   `Default`.
   - A `.docm`, `.dotx` or `.dotm` main type gives `UNSUPPORTED_TYPE`.
   - Any other type gives `CORRUPT_DOCUMENT`.

   python-docx raises the same generic `ValueError` for all three, so its message is never used.

Loader and traversal errors give `CORRUPT_DOCUMENT`: `ValueError`, `KeyError`, `TypeError`,
`AttributeError`, `IndexError`, ZIP and codec errors, `lxml.etree.LxmlError` and
`RecursionError`. The ZIP metadata checks are input guards, not memory or CPU isolation.

**XML loading.** Verified on python-docx 1.2.0 with lxml 6.2.1:
- `[Content_Types].xml`, the `.rels` parts, `document.xml` and the other XML parts are parsed with
  `resolve_entities=False`;
- a DTD with a `SYSTEM` entity in any of them reads no local file and fetches nothing;
- external relationships are skipped.

**Traversal (A5, A9).** The parser walks lxml elements in document order and never uses
descendant extraction for text.
- **Depth:** the body is depth 0. Entering a container (`w:sdt`, `w:sdtContent`, `w:customXml`,
  `w:tbl`, `w:tr`, `w:tc`, `w:hyperlink`, `w:ins`, `w:moveTo`, `w:smartTag`, `w:fldSimple`) adds
  1, and depth 65 gives `CORRUPT_DOCUMENT`. libxml2's own 256-level limit also gives
  `CORRUPT_DOCUMENT`.
- **Run text** follows python-docx's `CT_R.text` semantics: `w:t`, tab, break, carriage return,
  non-breaking hyphen and positional tab. `w:delText`, `w:instrText` and drawings are never read.
- **Included and excluded content:**
  - `w:ins` and `w:moveTo` are included, including inside a hyperlink;
  - `w:del` and `w:moveFrom` are excluded;
  - content controls are included, and a control showing placeholder text (`w:showingPlcHdr`) is
    skipped;
  - `w:sdt` and `w:customXml` wrappers around rows and cells are descended.
- **`mc:AlternateContent`** is never descended, so neither its Choice nor its Fallback is
  extracted. This intentional loss of unsupported alternate content is recorded with
  `DOCX_TEXTBOX_IGNORED` when it contains a text box.

**Tables (A3, A4).**
- A cell's paragraphs are joined with a space, cells with `" | "` and rows with `"
"`.
- A nested table is flattened in place: its cell texts are joined with a space inside the
  enclosing cell.
- A `gridSpan` cell appears once. Vertical-merge continuation cells (`w:vMerge` without a value,
  or with value `continue`) and legacy `w:hMerge` continuation cells are skipped.
- Empty cells and empty rows are omitted. **Omitted grid positions leave no placeholder**, so
  column alignment is not preserved.

**Headings (A7).**
- The `w:pStyle` id is resolved to the style's `w:name` through the styles part, obtained
  read-only with `part_related_by(RT.STYLES)`; `document.styles` is never used because it can
  add a part.
- `heading 1`–`heading 9` give heading levels 1–9, and `title` gives level 0.
- Name matching is case-insensitive. There is no `basedOn` inheritance and no formatting
  heuristic; anything else is a `paragraph`.

**Warnings (A6).** Warnings are sorted, unique strings in `RawDocument.warnings`. Detection never
returns text.

| Warning | Raised when |
|---|---|
| `DOCX_TRACKED_CHANGES` | The body contains `w:ins`, `w:del`, `w:moveFrom` or `w:moveTo` |
| `DOCX_TEXTBOX_IGNORED` | The body contains a WordprocessingML or VML `txbxContent` |
| `DOCX_HEADER_FOOTER_OMITTED` | A header or footer part contains non-whitespace `w:t` text |
| `DOCX_NOTES_OMITTED` | A footnotes or endnotes part contains non-whitespace `w:t` text |
| `DOCX_COMMENTS_OMITTED` | A comments part contains non-whitespace `w:t` text |

- Parts are found read-only, through `package.iter_parts()` and their content types.
  `Section.header` and `Section.footer` are never accessed.
- **On `NO_TEXT` these warnings are kept** (D-5, resolved in M2.4-T1 through the shared
  `NoExtractableText.warnings` mechanism, §5.7).

**Character limit:** see §7.2.2 (D-4). The M2.3d-1 limitations D-1 to D-3 are resolved in §7.2.2.

### 7.2.2 DOCX hardening D-1 to D-4 (M2.3d-2)

**Preflight order** (first failure wins; everything runs before `docx.Document`):

1. `FILE_TOO_LARGE`.
2. OLE magic → `LEGACY_OR_ENCRYPTED_OFFICE`.
3. Unreadable ZIP → `CORRUPT_DOCUMENT`.
4. `ZIP_LIMIT` (count, then declared total, then ratio).
5. Member names (§7.2.1 step 5).
6. Encrypted members.
   **Compression-method allowlist (M2.3d-HF2):** after this, any member whose central-directory
   `compress_type` is not stored (0) or deflated (8) gives `CORRUPT_DOCUMENT`. This applies to
   every entry, directories included. Python 3.13 `zipfile` calls `decompress(data)` for bzip2 and
   LZMA **without** a per-call output bound. Before this check, an 81-byte bzip2 member declaring
   1 KiB pushed peak traced memory from 2.4 MiB to 127 MiB in the integrity pass. Word writes only
   stored and deflated entries. The check runs before any member is opened.
7. `[Content_Types].xml` and `_rels/.rels` must both exist.
8. **Strict archive layout:** the data must start with a local header (`PK\x03\x04`) and the
   smallest `header_offset` must be 0; prepended data gives `CORRUPT_DOCUMENT`.

   **All-member integrity pass (M2.3d-HF, L-1):** directory entries hold no data. They are
   skipped by this pass, but the name, encryption and method checks still apply to them. Every
   non-directory member is read with
   `ZipFile.open`, in central-directory order, in 64 KiB chunks until EOF. This includes binary,
   empty and unreferenced members. Each chunk is discarded and nothing is written to disk.

   - A running total above `max_docx_uncompressed_bytes` gives `ZIP_LIMIT` immediately.
   - A CRC mismatch (detected by `zipfile`), a local-name mismatch, an overlap, a truncated stream
     or an unsupported method gives `CORRUPT_DOCUMENT`.
   - If the number of bytes returned is not equal to the declared `file_size`, the result is
     `CORRUPT_DOCUMENT`.

   The first failure stops the pass.
9. **D-1, DTD rejection:** `[Content_Types].xml` and `_rels/.rels` are scanned first. Every other
   XML member is then scanned, where an XML member is any member ending in `.xml` or `.rels`
   (casefolded), or whose effective content type ends in `+xml` or is `application/xml` or
   `text/xml`. The member name does not need to end in `.xml`.

   Each scan streams the member (no extraction to disk) through a **local**
   `lxml.etree.iterparse` with `resolve_entities=False`, `no_network=True`, `load_dtd=False`,
   `dtd_validation=False` and `huge_tree=False`. The scan stops at the first start tag; a DOCTYPE
   can appear only before it. Any doctype, internal subset or external DTD gives
   `CORRUPT_DOCUMENT`, and so does any XML, encoding or ZIP read error.

   The check is structured and encoding-aware: UTF-16 LE/BE and encoding declarations are handled
   by libxml2. A literal `<!DOCTYPE` inside CDATA or escaped text is not rejected.
10. **Content-type map:** OPC semantics, with no duplicate `Override` PartName and no duplicate
    `Default` Extension. Duplicates are checked in two views, `str.lower()` (the key python-docx
    1.2.0 uses) and `str.casefold()`. If the effective type of any member, or of the main part,
    differs between the two views, the result is `CORRUPT_DOCUMENT`. This closes the case where
    the loader treats a part as XML while the DTD scan does not (for example `straße` against
    `STRASSE`).
11. **D-2, main-part identity:** `_rels/.rels` must hold exactly one package-root
    `officeDocument` relationship, and it must not be `TargetMode="External"`. The target must
    contain no `\`, `:`, `?`, `#`, `%` or control character. After removing one leading `/`, its
    segments must not be empty, `.` or `..`. The resulting member must exist **exactly**.

    The effective type of that part is then checked: `WML_DOCUMENT_MAIN` continues; a
    `.docm`/`.dotx`/`.dotm` main type gives `UNSUPPORTED_TYPE`; anything else gives
    `CORRUPT_DOCUMENT`. The fixed `word/document.xml` requirement is removed: a decoy
    `word/document.xml` is ignored.
12. After loading, `document.part.partname` must equal the validated partname, otherwise
    `CORRUPT_DOCUMENT`. Every accepted target resolves identically in python-docx 1.2.0
    (`PackURI.from_rel_ref` joins with `/` and applies POSIX `abspath`).

**D-3, table cells:** `\r` and `\n` inside cell paragraph text become spaces. A nested table
inside a cell is flattened: each nested row becomes its cells joined by `" "`, and nested rows are
joined by `" "`. Top-level `" | "` and `"\n"`, merged-cell deduplication and paragraph line breaks
are unchanged.

**D-4, incremental character budget:** while runs are read (paragraphs, cells, nested tables;
each run counted once), a private budget keeps a **lower bound** of the normalized length. It
counts characters that are L*/N*, have combining class 0 and are not Hangul V/T jamo
(U+1160–U+11FF, U+D7B0–U+D7FF), plus 2 per block separator between counted blocks. NFC cannot
merge or delete such characters. A unit test re-proves this over the installed Unicode tables, so
the bound never over-counts.

`TOO_MUCH_TEXT` is raised as soon as the bound exceeds `max_document_chars`, and a test shows that
traversal stops early. The exact per-block normalized check is kept and remains authoritative. A
document whose normalized length equals the limit still parses; this was probed on 150 random
documents (exact limit accepted, limit − 1 rejected, no violations). This bounds extracted text
only. It is **not** a process memory limit; D1 remains responsible for process isolation.

**Adversarial behaviour (tested):**

| Case | Outcome |
|---|---|
| Wrong CRC, declared size too large or too small, or truncated stream in a member **no relationship reaches** (M2.3d-HF) | `CORRUPT_DOCUMENT` (before M2.3d-HF: parsed) |
| Local name differs from the central directory; central compression method 99 | `CORRUPT_DOCUMENT` |
| Prepended bytes | `CORRUPT_DOCUMENT` |
| Truncated deflate stream; CRC mismatch in a member that is **read** | `CORRUPT_DOCUMENT` |
| Declared size smaller than the real data in a member that is **read** | `CORRUPT_DOCUMENT`; zipfile caps output at the declared size |
| Duplicate names: exact, case-only, casefold-only | `CORRUPT_DOCUMENT` |
| Missing internal relationship target | `CORRUPT_DOCUMENT` |
| Invalid encoding declaration; declaration mismatch; nesting beyond 64 or 300 levels | `CORRUPT_DOCUMENT` |
| ZIP64 within all limits | Parsed |
| Bytes appended after the end record | Parsed; zipfile tolerates them, and every member is still validated |
| Circular relationship graph | Parsed; python-docx tracks visited parts, so traversal is bounded |
| External relationships; `w:altChunk` | Parsed; sockets blocked; altChunk content not extracted |
| Text node over 10,000,000 characters | `TOO_MUCH_TEXT` |

**Bounded ZIP integrity contract (Python 3.13.3 `zipfile`, verified by reading its source):**

*Guaranteed and tested:*
- Every non-directory member is decompressed through the standard reader before
  `docx.Document` is called.
- The bytes returned per member equal the declared `file_size`, and their CRC-32 equals the
  declared CRC.
- **Reader-visible bytes** are bounded. The bytes returned per member are capped at its
  `file_size` (`data[:self._left]`), and the running total of returned bytes never exceeds
  `max_docx_uncompressed_bytes`.
- **Actual decompression work is bounded only per call**, not as a whole. Only stored and
  deflated members are accepted, and each deflate call is limited by `max_length`
  (64 KiB chunks).
- This is **not** a process memory or CPU limit. Each member can be decompressed more than once
  (see "Cost" below), and library buffers are not accounted for. Hard process limits remain the
  responsibility of D1.
- Every byte that python-docx or the DTD scan can later read has therefore been CRC-verified.

*Not guaranteed. The standard library cannot detect these, and no custom ZIP parser is used:*
1. **Logical EOF is reached at `file_size`, not at the end of the compressed stream.** A member
   whose declared size is too small, with its CRC set to the CRC of the truncated prefix, is
   accepted. The surplus compressed data is never decompressed or exposed. This is covered by a
   known-limitation test.
2. **Bytes inside `compress_size` after the end of a deflate stream are not validated.**
3. **Local-header flags, method, sizes and CRC are not compared with the central directory.**
   The local name and entry overlap are checked; everything else is taken from the central
   directory.

**Consequence:** the parser sees exactly the bytes the central directory describes, and those
bytes are verified. Hidden or extra compressed data is never exposed to any component. The
following are **not** claimed:
- full structural ZIP validity;
- complete validation of the compressed stream;
- authenticity (CRC-32 detects corruption, not tampering).

**Real documents remain prohibited** until every gate in §16.1 has passed, including D1 and the
libxml2 reassessment (L-4).

**Accepted limitations (M2.3d-HF decision):**

- **L-2:** data after the end-of-central-directory record is tolerated (MVP).
- **L-3:** percent-encoded relationship targets are rejected as `CORRUPT_DOCUMENT`.
- **L-4:** libxml2 2.11.9 security verification on the Windows wheel remains a prerequisite for
  real documents (§16.1).
- **L-5:** `mc:AlternateContent` and textboxes are omitted on purpose.

**Cost:** every member is decompressed twice in the worst case: once by the integrity pass, then
again by the DTD scan (which reads the prolog only) and by package loading. Measured medians:

| Package | Before M2.3d-HF | After M2.3d-HF |
|---|---|---|
| Small (17 members) | 22.0 ms | 23.0 ms |
| 12 extra header/footer parts | 23.3 ms | 24.8 ms |
| 5 × 1 MiB incompressible binaries | 30.1 ms | 40.1 ms |

These are synthetic measurements on the development machine, not performance thresholds. The
M2.3d-HF2 method check reads only metadata.

### 7.3 TXT (stdlib only)

The decoding chain is deterministic and needs no detection library:
1. **BOM detection.** `EF BB BF` → `utf-8-sig`; `FF FE` / `FE FF` → `utf-16` (LE/BE). UTF-32 BOMs
   → `UNSUPPORTED_TYPE`.
2. **No BOM, NUL bytes present** (probably UTF-16 without a BOM, or a binary file) →
   `BINARY_TEXT_FILE`.
3. Strict `utf-8` decode.
4. If that fails, strict `cp1258`. This is the Windows Vietnamese code page, which encodes tones as
   *combining* marks; NFC then recomposes them, which is why normalization runs after decoding.
5. If that fails, strict `cp1252`.
6. If all fail → `BINARY_TEXT_FILE`. After decoding, a text with more than 1 % control characters
   (excluding `\t\n\r\f`) also gives `BINARY_TEXT_FILE`.

The encoding used is recorded in `ParsedDocument.encoding`. Blocks are split on blank lines, as
`text` blocks with `page=None`.

**Legacy encoding ambiguity (accepted, documented):** single-byte code pages cannot be
distinguished reliably, so the chain is a *policy*, not a detection:
- **cp1258 is tried before cp1252 and decodes almost every byte sequence.**
  - cp1252 is reached only when the file contains a byte that is undefined in cp1258 but defined
    in cp1252: `0x8A`, `0x8E`, `0x9A`, `0x9E` (`Š Ž š ž`).
  - A cp1252 text using `Ã Ì Ò Þ ì ò þ` (bytes `0xC3 0xCC 0xD2 0xDE 0xEC 0xF2 0xFE`) is decoded as
    cp1258 and silently gets Vietnamese letters or combining tones instead.
- **Legacy Vietnamese 8-bit encodings** (VNI, TCVN3/ABC, VISCII), still common in old documents,
  are not supported. They decode as cp1258 without error and produce mojibake.
- **UTF-16 without a BOM** is rejected as `BINARY_TEXT_FILE`, not guessed.
- Whenever the result came from `cp1258` or `cp1252`, `ParsedDocument.warnings` contains
  `TXT_LEGACY_ENCODING_GUESSED`, so the UI can tell the user to re-save the file as UTF-8. A
  UTF-8 decode that succeeds is trusted. Pure ASCII is identical in all three encodings.
- The chain and its order are part of `TXT_PARSER_VERSION`, so changing the order forces a
  re-index (§8.4).

TXT files above `max_txt_bytes` give `FILE_TOO_LARGE`.

- **Malformed BOM payload (R-3, verified in M2.4-T1).** A UTF-8 BOM followed by invalid UTF-8, a
  UTF-16 BOM followed by an odd number of bytes, or a UTF-16 BOM followed by an unpaired
  surrogate gives `CORRUPT_DOCUMENT`, not `BINARY_TEXT_FILE`. Tests cover the UTF-8 case, UTF-16
  LE with an odd byte count and UTF-16 BE with an unpaired high surrogate (M2.3b). M2.5 added
  UTF-16 LE with an unpaired high or low surrogate, UTF-16 BE with an odd byte count and UTF-16 BE
  with an unpaired low surrogate. All give `CORRUPT_DOCUMENT` without falling back to a legacy code
  page, and with safe diagnostics.
- **Newlines (R-2, M2.4-T1).** `txt.py` uses the public helper `normalize.unify_newlines`
  (`\r\n`, `\r`, U+2028 and U+2029 become `\n`) instead of a private function. Behaviour is
  unchanged.
- **Performance (R-1, open debt).** A 20 MiB synthetic TXT takes about 7–14 s, and
  `TOO_MUCH_TEXT` does not stop work early.

---

## 8. Deterministic chunking

### 8.1 Evaluation of the 1,000 / 150 defaults

| Factor | Assessment |
|---|---|
| Embedding fit | bge-m3 accepts up to 8,192 tokens. 1,000 characters of Vietnamese is about 200 words, roughly 300–400 XLM-R tokens, far inside the limit and in the range where dense retrieval is sharpest. |
| Prompt budget (M4) | `top_k = 5` gives at most about 5,000 characters, roughly 1.5–2k tokens, of sources. That fits beside the system prompt and history in a 4k–8k context for `qwen2.5:7b` or `qwen3:4b`. |
| Citation precision | About one or two paragraphs per chunk. Snippets are readable and page attribution is exact because chunks never cross pages (§8.2). |
| Overlap | 150 characters (15 %) is about one sentence, so a fact that straddles a boundary survives in one chunk. Storage cost is about 1.18× the text. |
| Risk | Character-based sizing ignores token density. Dense tables may produce weaker embeddings. |

**Recommendation:** keep **1,000 / 150** as the defaults, with configurable values validated as in
§5.1. Re-evaluate in M3 with a synthetic retrieval set (recall@5 at 700/100, 1000/150 and
1500/200). **Approved (D9, 2026-12-08):** 1,000 / 150 with PDF page boundaries. Changing either
value changes the `pipeline_fingerprint`, which triggers a re-index (§8.4).

### 8.2 Algorithm (CHUNKER_VERSION `chunk-1`)

1. **Segments.** For PDF, one segment per page (chunks **never cross pages**, so every chunk has
   one page). For DOCX and TXT, the whole `text` is one segment. Offsets are global (relative to
   `ParsedDocument.text`).
2. Within a segment `s[a:b]`, a greedy window runs. Starting at `start = a`:
   - `hard_end = min(start + size, b)`. If `hard_end == b`, then `end = b`.
   - Otherwise, search `s[start + size // 2 : hard_end]` for the **last** boundary of the
     highest-priority kind that occurs. The kinds, in priority order, are:
     1. `"\n\n"` (block);
     2. `"\n"` (line or table row);
     3. a sentence end: a `.`, `!`, `?`, `…` or `;` followed by whitespace;
     4. whitespace;
     5. a hard cut.
   - `end` is set just after the boundary.
   - A hard cut moves back over at most **32** code points while `text[end]` is a combining mark
     (`unicodedata.combining(c) != 0`) or a ZWJ/variation selector. If no safe position is found
     within those 32 code points, or moving back would reach `start + size // 2`, the cut stays
     at `hard_end`. This splits the pathological sequence, which is accepted.
3. Trim whitespace from both ends of `[start, end)` by adjusting the offsets, **not** the text.
   Emit the chunk if it contains any non-whitespace character.
4. If `end == b`, the segment is done. Otherwise the next start is `max(end - overlap, start + 1)`,
   advanced to the next word start, but by at most `overlap` characters and never past `end`, so
   the overlap begins on a whole word. Progression always uses the **untrimmed** `end`.

**Guaranteed progress, for any input** including pathological Unicode: zalgo text with thousands
of combining marks, a single 10 MB "word", text that is all whitespace, all `\n`, emoji ZWJ
sequences, or many astral code points.
- Every non-final window satisfies `end ≥ start + size // 2 − 32`.
- The next start is `≥ end − overlap`.
- With validated settings (`overlap ≤ size // 4`, `size ≥ 200`), each iteration advances by at
  least `size // 4 − 32 ≥ 18` code points, and in every case by at least 1.
- The loop therefore ends after at most `len(segment)` iterations. Each iteration scans at most
  `size` code points, and boundaries are found by plain scanning without backtracking regular
  expressions. The total work is `O(len(text) · size / (size // 4 − 32))`, which is linear in the
  text length.
- Grapheme clusters other than base-plus-combining sequences can be split at hard cuts. That is
  accepted and documented.
5. Guarantees, verified by property tests with a fixed-seed corpus:
   - `len(chunk.text) ≤ size`;
   - chunks are in order, and `chunk.text == document.text[char_start:char_end]`;
   - every non-whitespace character of every segment is in at least one chunk;
   - consecutive chunks in the same segment overlap by `≤ overlap` characters;
   - the output is identical across runs and machines;
   - the number of chunks is at most `max_chunks_per_document`, otherwise `TOO_MANY_CHUNKS`.

Block and heading provenance: `block_start` and `block_end` come from a binary search over block
spans. `heading_path` is the stack of DOCX headings in effect at `char_start`.

#### 8.2.1 Implementation record (`chunk-1`, M2.4-T2)

The exact rules below are pinned by tests and by an independent reference implementation that
matched the chunker on 1,500 randomized documents. Changing any of them requires bumping
`CHUNKER_VERSION`.
- **Segments.** PDF: consecutive blocks with the same `page` form one segment, and a PDF block
  without a page is a `ValueError`. DOCX and TXT: one segment from the first block start to the
  last block end.
- **Window.** `hard_end = min(start + size, b)`; the search region is `[start + size // 2,
  hard_end)`, and a match must lie entirely inside it. The last match of the highest priority
  present wins, and `end` is placed:
  1. `"\n\n"` at `i` → `end = i + 2`;
  2. `"\n"` at `i` → `end = i + 1`;
  3. one of `. ! ? … ;` at `i` followed by whitespace at `i + 1` → `end = i + 2`;
  4. whitespace (`str.isspace`) at `i` → `end = i + 1`;
  5. hard cut at `hard_end`, moved back over at most 32 code points while `text[end]` is a
     *joiner*: `unicodedata.combining(c) != 0`, U+200D, U+FE00–U+FE0F or U+E0100–U+E01EF. If a
     joiner is still there after 32 steps, or `end` reaches the region start, the cut stays at
     `hard_end`.

  Priorities 1–2 use bounded `str.rfind`; 3–4 use one backward scan of the region. There are no
  regular expressions and no rescans of the document.
- **Trimming.** Leading and trailing whitespace is removed by moving the offsets; a window that
  is only whitespace emits nothing.
- **Next start.** `nxt = max(end - overlap, start + 1)`. If `nxt` is not a word start (a
  non-whitespace code point at the segment start or after whitespace), the first word start in
  `[nxt, min(nxt + overlap, end))` is used; otherwise `nxt` stays. Progression uses the untrimmed
  `end`.
- **Progress bound (derived from the implementation).** Every non-final window ends at
  `end > start + size // 2`: a boundary match lies inside the search region, and a hard-cut
  back-off that would reach the region start falls back to `hard_end`. Because the next start is
  `>= end - overlap`, each iteration advances by at least `size // 2 + 1 - overlap`. Under the
  validated settings (`size >= 200`, `overlap <= size // 4`) that is at least `size // 4 + 1`
  (at least 51), and 351 at the default 1,000/150. This is tighter than, and consistent with, the
  conservative §8.2 statement (`>= size // 4 - 32`). A segment therefore needs at most
  `ceil(len / (size // 4 + 1)) + 1` windows; the tests assert the looser
  `ceil(len / (size // 4 - 32)) + 1`. Each window scans at most `size` code points, so the work is
  linear in the text length. The bound was checked on 3,000 random documents, and an adversarial
  input with whitespace exactly at the start of each search region reaches it (351 at 1,000/150).
- **Observed on stress fixtures (not a bound).** At 1,000/150 the review measured a minimum
  advance of 849–850 code points for 10,000 combining marks on one base letter, a
  2,000,000-character string without whitespace, emoji ZWJ sequences and repeated punctuation.
  These inputs have no usable boundary, so windows end at or just before `hard_end`
  (`size - overlap` = 850, or 849 after a one-code-point joiner back-off). Inputs with boundaries
  early in the search region advance less, down to the bound above.
- **Limits.** `TOO_MANY_CHUNKS` is raised before the chunk that would exceed
  `max_chunks_per_document` is created, with no cause or context.
- **Grapheme limitation.** Runs of more than 32 joiners, and clusters not built from joiners
  (for example regional-indicator flag pairs), can be split at a hard cut. A hard maximum chunk
  length and intact arbitrary grapheme clusters cannot both be guaranteed; the maximum length wins.
- **Headings (H-0).** One pass keeps a stack of `(level, label)`. For a block with
  `heading_level is not None`, entries with a level `>=` the new level are removed and the new
  heading is pushed, so a `Title` (level 0) clears the stack. The label is the heading text's
  first 120 code points, with trailing whitespace removed. A chunk takes the stack in effect after
  its `block_start`. If the stack is deeper than 3: with a `Title` at the bottom, the path is the
  Title plus the two most specific headings; otherwise it is the three most specific headings.
  Tested: skipped levels (H1 → H3 → H2), consecutive titles, repeated identical headings, section
  transitions, depth above 3 with and without a Title, and truncation of astral labels. PDF and TXT
  chunks have `()`.

### 8.3 Compatibility with M3 and M4

| Need | Provided by |
|---|---|
| Chroma document text | `DocumentChunk.text` |
| Chroma metadata `{document_id, page, chunk_index, path}` (ARCHITECTURE §6) | `page_start`, `chunk_index`, `rel_path`; `document_id` is added by M3. Proposed extra metadata: `chunk_id`, `char_start`, `char_end`, `pipeline_fingerprint`, `text_sha256`. |
| Skip unchanged files (FR-IDX-7) | `source_sha256` **and** `pipeline_fingerprint` must both match. M3 stores both per document (new columns in the M3 migration). |
| M4 citation `{document_id, page, chunk_id, snippet}` | `chunk_id`, `page_start`, `text`. Snippets are cut from the chunk text, never re-extracted from the file. |
| Citation snapshot integrity | `text_sha256` |

### 8.4 Stable identifiers and versioning (D7, approved)

**Version constants.** These are bumped by hand in the same change that alters the output of a
stage: `PDF_PARSER_VERSION`, `DOCX_PARSER_VERSION`, `TXT_PARSER_VERSION` (`"pdf-1"`, …),
`NORMALIZER_VERSION` (`"norm-1"`), `CHUNKER_VERSION` (`"chunk-1"`) and `CHUNK_ID_SCHEME`
(`"cid-1"`). Golden tests (§13.1 item 7) pin the output of one fixture per type, so an unbumped
behaviour change fails the build.

**Pipeline fingerprint.** It is computed per file type and covers **every input that can change
successful output**:

```python
fingerprint_input = {
    "parser": PDF_PARSER_VERSION,              # or DOCX_/TXT_ for that type
    "normalizer": NORMALIZER_VERSION,
    "chunker": CHUNKER_VERSION,
    "chunk_id_scheme": CHUNK_ID_SCHEME,
    "chunk_size": limits.chunk_size,
    "chunk_overlap": limits.chunk_overlap,
    "unicode": unicodedata.unidata_version,    # NFC/casing tables follow the Python build
    "libs": {"pypdf": "7.2.0"},                # see the exact inputs below
    "options": {...},                          # see the exact inputs below
}
canonical = json.dumps(fingerprint_input, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
pipeline_fingerprint = "pf1_" + sha256(canonical.encode("ascii")).hexdigest()[:24]
pipeline_version = f"{parser}+{normalizer}+{chunker}:{chunk_size}/{chunk_overlap}"  # display only
```

- **Exact library and policy inputs (M2.3a, approved).** Versions are read at runtime, never
  hard-coded: distributions through `importlib.metadata.version()`, and libxml2 through
  `".".join(map(str, lxml.etree.LIBXML_VERSION))`.

  | Type | `libs` | `options` |
  |---|---|---|
  | PDF | `{"pypdf": <version>}` | `{"extraction_mode": "plain", "encryption_policy": "rc4-standard-v1v2", "pypdf_config": {"disable_legacy_handling": true, "jbig2dec_binary": null}}` |
  | DOCX | `{"python-docx": <version>, "lxml": <version>, "libxml2": <runtime version>}` | `{"docx_headers": false, "tracked_changes": "accept", "content_controls": "include-no-placeholder"}` |
  | TXT | `{}` | `{}` |

  - The PDF `pypdf_config` lists **only the overridden values**. Changing the override set, or
    a pypdf default, changes the fingerprint (pypdf defaults enter through the pypdf version).
  - Narrowing the encryption policy can turn a parsed document into a failure, so the policy id
    is an input.
  - The installed AES provider and the `cryptography` version are **excluded**: AES is always
    rejected, and RC4 output is provider-independent (§7.1).
- The fingerprint **excludes** limits that only *reject* files and never change accepted output:
  `max_file_bytes`, page, char, zip and discovery limits. Raising a limit lets a previously
  failed file index, and that file is retried anyway because its status is `failed`.
- **Re-index rule for M3:** a document is skipped only if its stored `source_sha256` *and*
  `pipeline_fingerprint` both equal the current values. Any of these forces re-parsing and
  replacement of all its chunks:
  - a version bump;
  - a chunk setting change;
  - a pypdf, python-docx or lxml upgrade;
  - a Python upgrade with new Unicode tables.

**Implementation notes (M2.4-T2).**
- `pipeline_fingerprint` lives in `models.py` and imports the version constants inside the
  function, so there is no import cycle. Importing `localmind.ingestion.parsers` loads pypdf,
  python-docx and lxml for every file type; only the *values* are type-specific.
- Runtime versions come from three small providers, `_distribution_version(name)`
  (`importlib.metadata.version`), `_libxml2_version()` and `_unicode_version()`. Tests replace
  them to pin goldens. A missing distribution raises `PackageNotFoundError`, which propagates;
  no default version is ever substituted. The TXT fingerprint never calls the library providers
  (tested with a recording stub).
- The PDF `pypdf_config` values are read from `parsers.pdf.PDF_PYPDF_CONFIGURATION`, so the
  fingerprint cannot drift from the configuration actually used. The policy id
  `"rc4-standard-v1v2"` is a constant in `models.py`.
- `pipeline_version(file_type, limits)` returns the display label, for example
  `"txt-1+norm-1+chunk-1:1000/150"`.
- With the pinned test versions (pypdf 7.2.0, python-docx 1.2.0, lxml 6.2.1, libxml2 2.11.9,
  Unicode 15.1.0) and the default 1,000/150, the goldens are `pf1_eee7b334d2c2e2a9a492e518` (PDF),
  `pf1_4cc4751f67cf449586b30009` (DOCX) and `pf1_7d59de2e6fb588b474f06909` (TXT). They equal the
  runtime values on the development machine (Python 3.13.3). Eleven golden values (3
  fingerprints, 4 chunk ids, 4 `text_sha256`) were reproduced by an independent script.
- Repeatability is tested in two isolated (`-I`) child processes, each with its own random hash
  seed and an explicit check that it imports the tested source tree.

**Chunk id serialization (exact).**

```python
fields = [
    CHUNK_ID_SCHEME,          # "cid-1"
    directory_id,             # as configured, ASCII per config pattern
    path_key,                 # NFC(rel_path), "/" separators, original case, no leading "/"
    source_sha256,            # 64 lowercase hex
    pipeline_fingerprint,     # "pf1_…"
    str(chunk_index),         # base-10 ASCII, no sign, no padding
    str(char_start),
    str(char_end),
]
assert all("\x1f" not in f for f in fields)          # unit separator never occurs in inputs
payload = "\x1f".join(fields).encode("utf-8")
chunk_id = "c_" + hashlib.sha256(payload).hexdigest()[:32]   # 128 bits, lowercase hex
```

- The id uses `path_key` (NFC), not the physical `rel_path`, so a file keeps its ids if a sync tool
  rewrites its name between NFC and NFD forms. `path_key` keeps the original case, so no case
  folding enters the id and it does not depend on Unicode casing tables. Renaming a file, including
  a change of case only, produces new ids. This is correct, because M3 treats the file as a new
  document.
- The fingerprint and the ids are computed **only** in M2 (`pipeline_fingerprint()`, chunker). M3
  stores and compares them as opaque strings and never re-implements them (R5).
- The id is **stable** across re-runs, restarts and machines with the same fingerprint. It
  **changes** when the path, the content or the fingerprint changes. Identical files in different
  folders do not collide. It does not depend on SQLite ids, so M2 stays database-free.
- Golden tests pin the exact id strings, so any serialization change requires bumping
  `CHUNK_ID_SCHEME`.
- **Contract impact.** API_CONTRACT shows `chunk_id: "7b2e…:12"`. The id is opaque to clients, and
  the example is updated in M3 or M4.

---

## 9. Dependency decisions (exact pins approved in M2.3a, §9.1)

| Package | Proposed constraint | License | Why | Status |
|---|---|---|---|---|
| `pypdf` | `==7.2.0` | BSD-3-Clause | Pure Python, no C extensions or system libraries; per-page text; already the documented choice (ARCHITECTURE §9) | **Approved (D8, M2.3a)** |
| `python-docx` | `==1.2.0` | MIT | Standard DOCX reader; safe lxml parser settings; can also *create* DOCX for synthetic test fixtures | **Approved (D8, M2.3a)** |
| `lxml` (transitive, pinned directly) | `==6.2.1` | BSD-3-Clause | XML parsing for python-docx; 6.2.1 is the minimum carrying the complete GHSA-59qx-3jjv-x996 fix for `resolve_entities=False` parsers | **Approved (D8, M2.3a)** |
| `cryptography` | not a project dependency | — | Only needed for AES-encrypted PDFs | **Not a project dependency (D2).** It is present in the owner's `.venv` (51.0.1, with `cffi` 2.1.1) and is kept, not removed. AES and other unsupported schemes are rejected deterministically (§7.1) |
| `charset-normalizer` / `chardet` | — | — | Heuristic, non-deterministic across versions | Rejected: TXT uses a fixed decoding chain |
| PyMuPDF (`fitz`) | — | AGPL-3 | Better layout and speed | Rejected: license, C code, larger attack surface |
| `pdfminer.six` / `pdfplumber` | — | MIT | Better layout analysis | Deferred: slower; a possible fallback if Vietnamese PDF quality is poor in M3 evaluation |
| `unstructured`, LangChain loaders | — | — | Heavy transitive trees, network-capable extras | Rejected (ARCHITECTURE §9) |
| `hypothesis` | — | MPL-2 | Property testing | Not needed: a fixed-seed stdlib `random` corpus gives deterministic property tests |

**Python (D8, approved):** keep the existing **Python 3.13.3** `.venv` and preserve
`requires-python >=3.12` compatibility. Code must not use 3.13-only APIs, and `ruff`'s
`target-version = "py312"` enforces the syntax side.

**Pin-selection checklist for M2.3.** Nothing is installed before the owner approves the result.
For each of pypdf (6.x vs 7.x), python-docx and lxml, M2.3 must record in the report:
1. the exact candidate version and its release date;
2. changelog and security advisories (GHSA/CVE) fixed in or affecting that version, especially
   decompression or recursion limits and infinite-loop fixes in pypdf;
3. its Python support range: it must cover 3.12 and 3.13, with a `cp313-win_amd64` wheel for lxml;
4. API changes affecting §7, for example `extract_text`, encryption handling, `DependencyError`
   and limit constants;
5. the transitive dependencies it adds; anything beyond `lxml` and `typing_extensions` needs
   owner approval.

The pins go into `pyproject.toml` as `==` for the application lock, or as a narrow range if the
owner prefers, together with the version strings that enter the pipeline fingerprint (§8.4).

### 9.1 Verified pins and API record (M2.3a, 2026-12-08)

**Selection.**
- pypdf 7.2.0 was released on 2026-11-26. It carries every 7.x security fix: limits on XFA
  decoding work, image sizes, cross-reference stream work, page-label size, indexed colour-space
  lookup tables and the embedded-files API, plus strictly increasing object-stream offsets. 7.3.0
  (2026-12-06) has no security entries and was too new at review time.
- python-docx 1.2.0 was released on 2025-06-16.
- lxml 6.2.1 was released on 2026-11-29.
- OSV lists **no advisory affecting any of the three versions**. pypdf's 119 historical advisories
  are fixed by 6.21.4 or earlier. python-docx `CVE-2016-5851` (XXE) is fixed in 0.8.6. The latest
  lxml advisories are `CVE-2026-41066` (fixed in 6.1.0) and `GHSA-59qx-3jjv-x996` (fixed in 6.2.0
  and completed in 6.2.1).

**Package facts.**
- **Python and wheels:** pypdf requires `>=3.10` and python-docx `>=3.9`; both ship as
  `py3-none-any` wheels. lxml requires `>=3.8` and ships `cp312-win_amd64` and `cp313-win_amd64`
  wheels. All three cover Python 3.12 and 3.13.
- **Dependency tree:**
  - `pypdf` has no required dependency on Python 3.11 or later, and no extras are installed.
  - `python-docx` requires `lxml>=3.1.0` (pinned to 6.2.1) and `typing_extensions>=4.9.0`
    (4.16.0 is installed).
  - No other transitive dependency is added.
- **Wheel SHA-256** (from PyPI JSON):
  - pypdf 7.2.0: `5edb9b033dd55cecead9303370e6854c1a3b979669bde1c46024cde0228405b1`;
  - python-docx 1.2.0: `3fd478f3250fbbbfd3b94fe1e985955737c145627498896a8a6bf81f4baf66c7`;
  - lxml 6.2.1 `cp313-win_amd64`: `312dcab1b25318de631490c7ba849bf4fcaa93715a3f79ac1ef05c4f2835a368`;
  - lxml 6.2.1 `cp312-win_amd64`: `104de12ae0c6fae326225dd5f4b04e73226378acab0e4656b151515a7ab8fff7`.
- **Installed (owner, verified with `importlib.metadata`):**
  - pypdf 7.2.0, python-docx 1.2.0 and lxml 6.2.1;
  - libxml2 2.11.9 (both compiled and runtime) and libxslt 1.1.45;
  - `pip check` is clean;
  - no `pycryptodome` is installed. pypdf's active crypt provider is `cryptography` 51.0.1.

**pypdf 7.2.0 API (verified by import and introspection).**
- `Configuration`, `apply_configuration(configuration=None, **overwrites)` (a context manager) and
  `get_configuration()` are exported from `pypdf`.
- A scoped override is visible inside the `with` block and reset after it.
- Fields and defaults relevant to M2:

  | Field | Default |
  |---|---|
  | `zlib_maximum_output_length` | 75,000,000 |
  | `lzw_maximum_output_length` | 75,000,000 |
  | `run_length_maximum_output_length` | 75,000,000 |
  | `brotli_maximum_output_length` | 75,000,000 |
  | `jbig2_maximum_output_length` | 75,000,000 |
  | `maximum_declared_stream_length` | 75,000,000 |
  | `array_based_stream_maximum_output_length` | 75,000,000 |
  | `image_maximum_buffer_size` | 75,000,000 |
  | `zlib_maximum_recovery_input_length` | 5,000,000 |
  | `flate_maximum_columns` | 250,000 |
  | `flate_maximum_row_length` | 4,000,000 |
  | `stream_filters_maximum_length` | 16 |
  | `stream_decoding_work_maximum_length` | 300,000,000 |
  | `stream_parsing_work_maximum_count` | 2,000,000 |
  | `array_maximum_element_count` | 100,000 |
  | `dictionary_maximum_element_count` | 100,000 |
  | `page_tree_maximum_depth` | 100 |
  | `page_tree_maximum_entries` | 100,000 |
  | `page_tree_maximum_page_entries` | 2,000,000 |
  | `xform_maximum_invocations_per_extraction` | 5,000 |
  | `disable_legacy_handling` | `False` |
  | `jbig2dec_binary` | a factory: a filesystem search, `None` on this machine |

- `xmp_maximum_nesting_depth`, present in 7.3.0, does **not** exist in 7.2.0. XMP is ignored by M2.
- The deprecated module constants (`ZLIB_MAX_OUTPUT_LENGTH` and similar) must not be used.
- Exceptions:
  - `LimitReachedError` is a `PyPdfError`;
  - `FileNotDecryptedError` is a `PdfReadError`;
  - `DependencyError` is a plain `Exception`;
  - `PasswordType` is exported from `pypdf`.
- Encryption dictionaries produced by pypdf's writer:

  | Algorithm | `/V` | `/R` | Crypt filter |
  |---|---|---|---|
  | RC4-40 | 1 | 2 | — |
  | RC4-128 | 2 | 3 | — |
  | AES-128 | 4 | 4 | `/CFM /AESV2` |
  | AES-256-R5 | 5 | 5 | `/CFM /AESV3` |
  | AES-256 | 5 | 6 | `/CFM /AESV3` |

**Remaining security uncertainties (recorded, not blocking M2.3).**
1. **libxml2 backports on Windows: NOT VERIFIED.** The Windows lxml wheel bundles libxml2
   **2.11.9** (from `libxml2-win-binaries` 2026.11.23), not the 2.14.x line named in lxml's
   changelog. Whether every upstream libxml2 security fix after 2.11.9 is backported is not
   verified. lxml 6.2.1 states that its GHSA-59qx-3jjv-x996 mitigation covers libxml2 < 2.13.
2. **pypdf guards are not a memory cap.** See §7.1. A hard RSS bound needs the D1 worker.
3. **`disable_legacy_handling` is temporary upstream.** On every pypdf bump, check that it still
   exists and that the defaults are unchanged.
4. **`NotImplementedError` (resolved in M2.3c-HF).** pypdf 7.2.0 raises it for a non-`/Standard`
   handler, verified with `/Adobe.PubSec`. The policy hook rejects such dictionaries first,
   through a private signal. Any library `NotImplementedError` gives `CORRUPT_DOCUMENT`.
5. **RC4 `/V 4` (`/CFM /V2`) PDFs are rejected** until a verified fixture exists. This is a
   deliberate availability trade-off.
6. **The `cryptography` package in `.venv` is undeclared and of unknown origin.** The policy makes
   results independent of it.
7. **The custom DOCX traversal (§7.2 item 4) is new parsing logic over lxml.** It is covered only
   by synthetic fixtures (§13.2).
8. **The PDF encryption policy relies on a private pypdf hook** (§7.1, M2.3c). Its failure modes
   are fail-closed: an import-time compatibility check, an invocation flag and a public
   post-construction re-check. They guarantee rejection, not the absence of AES operations. The
   pre-decryption guarantee holds only on the tested path, where the pinned pypdf 7.2.0 honours the
   hook. A bypassed hook could still let pypdf attempt decryption inside `__init__`.

---

## 10. Resource limits and isolation

| Resource | Limit (default) | Enforced where | Error |
|---|---|---|---|
| File size | 50 MiB (`LOCALMIND_MAX_FILE_MB`) | discovery (skip and count) and `fstat(handle)` | `FILE_TOO_LARGE` |
| TXT size | 20 MiB | txt parser, before decoding | `FILE_TOO_LARGE` |
| PDF pages | 2,000 | before extraction | `TOO_MANY_PAGES` |
| Extracted text | 5,000,000 characters | parsers (running total), normalizer | `TOO_MUCH_TEXT` |
| Chunks per document | 10,000 | chunker | `TOO_MANY_CHUNKS` |
| DOCX zip (input guard only) | 2,000 members; 200 MiB declared; ratio 100 for members over 1 MiB | zip metadata pre-check; not resource isolation | `ZIP_LIMIT` |
| PDF stream decompression | pypdf built-in ceilings | pypdf | `CORRUPT_DOCUMENT` / `TOO_MUCH_TEXT` |
| Discovery | depth 32; 200,000 entries; 20,000 files | discovery | `complete=False` (deletion reconciliation forbidden) |
| Path | 255 characters per component; 32,767 in total | lexical policy | `INVALID_PATH` |
| CPU time per file | 120 s wall clock | **isolation boundary** (D1; required before real documents) | `PARSE_TIMEOUT` |
| Memory per file | about 50 MiB of input in RAM, plus parser overhead (a 50 MiB PDF may use several hundred MiB) | isolation worker; Windows Job Object limits are not used (no pywin32) | worker crash → `CORRUPT_DOCUMENT` |

**Isolation (D1, approved with conditions, 2026-12-08).**
- **Decision.** Parsing runs behind a **subprocess isolation boundary**. A Python thread cannot be
  killed, so an in-process timeout is not a real bound. The design is a `multiprocessing` *spawn*
  worker that:
  - handles one file at a time and receives only `(directory_id, rel_path, limits)`;
  - returns an `IngestionResult`;
  - is terminated on timeout (`PARSE_TIMEOUT`) and recycled every N files.

  A worker crash or abnormal exit becomes `failed / PARSER_CRASHED`.
- **Timing.**
  - **M2.2:** no subprocess code is required.
  - **M2.3:** synthetic parser tests may run in-process.
  - **Before processing any real document**, parser execution must be bounded by this boundary.
  - It must be integrated **no later than the M2 → M3 transition to production ingestion**, that
    is, before `IndexingService` reads a configured approved directory.

  M2 keeps `ingest_file` and its inputs and outputs picklable, and defines `ParseTimeout` /
  `PARSER_CRASHED`, so the boundary can wrap it unchanged.
- **What it is not.**
  - A timeout bounds wall-clock time only. It is **not a memory limit**: a worker can still grow
    until the OS refuses memory, and without Windows Job Objects (no pywin32, no new dependency)
    there is no hard RSS cap.
  - It is **not a security sandbox**: the worker runs as the same user, with the same filesystem
    and network rights.
  - Memory exposure is reduced only by the input limits in this table. A memory cap and sandboxing
    are open items for M3 and must not be claimed in user-facing documentation.

---

## 11. Failure handling

| Situation | Scope | Behaviour |
|---|---|---|
| Root fails a configuration check at startup | job/config | `RootRejected(ROOT_REJECTED)` from `PathGuard()`. Indexing for that `directory_id` is disabled; chat still works. |
| Root missing, unreadable (`PermissionError`) or unverifiable during a job | job | `RootRejected(ROOT_UNAVAILABLE)` propagates from `discover` or `ingest_file`. The job fails, and **no** documents are marked deleted. |
| Root replaced or re-pointed (identity, volume or filesystem changed) | job | `RootRejected(ROOT_CHANGED)`, handled the same way. |
| Discovery incomplete (`ENTRY_LIMIT`, `DEPTH_LIMIT`, `FILE_LIMIT`, `DIRECTORY_UNREADABLE`) | job | The report has `complete=False`. Listed files may be indexed. **Deletion reconciliation is forbidden.** The job reports the reasons. |
| File deleted between discovery and read | file | `NOT_FOUND` (retryable). M3 marks a document deleted only when it is absent from a **complete** discovery. |
| File unreadable (`PermissionError`) | file | `PERMISSION_DENIED` (retryable). It is not treated as deleted. |
| File excluded by D10 when opened directly | file | `EXCLUDED_NAME`. |
| File changed during the read | file | `FILE_CHANGED` (retryable), retried at most once by M3. |
| Encrypted, corrupt, legacy or binary file | file | Typed error → `failed` with a code. The job continues. |
| No letters or digits at all (scanned or empty) | file | `NO_TEXT` → `no_text` status (FR-IDX-9). |
| Partial scan | file | `parsed`; `empty_pages` lists the pages without text. |
| Limit exceeded | file | `ResourceLimitExceeded` → `failed`; the safe message includes the limit value. |
| Parser timeout or crash (once D1 exists) | file | `PARSE_TIMEOUT` / `PARSER_CRASHED` → `failed`. |
| Unexpected exception | bug | Propagates out of `ingest_file`. In production, M3's per-file safety net records `failed / INTERNAL_ERROR` and logs only the exception class name. |

**Logging and privacy (R7).**
- **Allowed fields:** `directory_id`, `path_ref` (§5.2), `file_type`, `size`, error `code`, chunk
  count, duration, `pipeline_fingerprint` and discovery counts.
- **Never logged, at any level:**
  - document text, snippets or chunk text;
  - file or directory names, `rel_path`, `path_key`, `final_path` or any absolute path,
    including the configured roots;
  - raw parser, `zipfile`, lxml or OS exception messages, and tracebacks of library exceptions.
- `rel_path` and `final_path` exist only in return values, for M3 to store and show to the owner.
- A test captures all log records (`caplog`, all loggers, `DEBUG`) for every failure case and
  asserts that no fixture text, file name or temporary path appears in them.

## 12. Threat model (STRIDE, ingestion surface)

| # | Threat | Vector | Control | Residual risk |
|---|---|---|---|---|
| T1 | Read files outside the approved roots (Information disclosure) | `..`, absolute paths, UNC, device paths, ADS, reserved names, excluded names | Lexical policy (§6.2); the API passes only `directory_id` + discovered `rel_path`; ordinal final-path containment (§6.1) | Relies on the correctness of the lexical policy and of `GetFinalPathNameByHandleW` on the filesystem stack; not a sandbox (§6.4) |
| T2 | Link escape | symlink, junction, mount point or hard link inside the root, possibly swapped concurrently | No-follow discovery, component `lstat` walk, handle identity and final-path check, `nlink == 1` | `os.open` follows a concurrently swapped reparse point **before** rejection (D4 deferred); a race can change *which* in-root file is opened; a hard link created after the check is not seen for that read |
| T3 | Network or device access through a file open | cloud placeholders, symlink to a UNC target, DOCX external relationships, network/subst roots | Remote, unknown and unsupported volumes refused (§6.1); offline/recall/reparse attributes rejected; python-docx never fetches | **Not zero.** Open-time side effects remain possible under a concurrent swap: cloud recall, an SMB connection (with possible NTLM credential exposure), a device or pipe open (§6.4); reassessed under D4 before real documents |
| T4 | Denial of service (memory) | zip bomb, huge PDF, huge TXT, deep XML | Size, page and char limits; ZIP metadata input guards; lxml defaults | Parser-internal allocations within a 50 MiB input are not capped; the D1 timeout is **not** a memory limit; a hard RSS cap remains open (M3) |
| T5 | Denial of service (CPU) | pathological PDF content streams, regex backtracking, pathological Unicode | Linear-time normalizer and chunker (§8.2); per-file timeout at the D1 boundary | Unbounded until D1 is integrated; real documents must not be processed before then |
| T6 | Denial of service (tree) | million-file directory, deep nesting, junction loops | Entry counter applied to actual enumeration, depth and file limits; links never followed | Partial (incomplete) results by design; deletion reconciliation blocked |
| T7 | Tampering with the index | file changed during the read | Hash over the bytes parsed; size, mtime and identity re-check on the same handle | Same-size rewrite within the mtime granularity |
| T8 | Disclosure through logs or errors | exception messages, file names, paths | Codes, `path_ref` and fixed safe messages only; library exceptions re-raised `from None`; pypdf records filtered (§11) | Relies on tests covering every failure path |
| T9 | Prompt injection via document text | malicious instructions inside documents | Out of M2: M4 wraps sources as data (ARCHITECTURE §7). M2 preserves text verbatim, so injection-pattern filtering would only give false confidence. | Handled in M4 |
| T10 | Elevation through a parser bug | memory-unsafe code | Pure-Python pypdf; lxml (C) is the only native parser, with safe settings; pinned versions | Upstream CVEs: track them on dependency bumps; the D1 boundary is not a sandbox |
| T11 | Indexing LocalMind's own secrets | a root overlapping `data/`, `.env`, the repository or the venv | Protected-location overlap check with trusted inputs (§6.1); dot-names excluded (D10) | Secrets stored elsewhere inside an approved root are indexed if they are `.pdf`, `.docx` or `.txt` (by design: the owner chose the root) |
---

## 13. Acceptance criteria

### 13.1 Functional
1. `discover` lists exactly the supported, visible, regular files of a synthetic tree, in the
   documented order, with skip reasons counted and `complete=True`. Running it twice gives
   identical reports, and so does a tree created in a different order.
2. Unicode paths such as `Tài liệu/ghi chú.txt` and `Hợp đồng 2026.docx` are discovered, read and
   parsed, in both forms:
   - **NFC-stored names:** `rel_path == path_key`.
   - **NFD-stored names:** created with decomposed code points. `rel_path` keeps the NFD spelling
     and opens the file; `path_key` is NFC; the chunk ids equal those of the same bytes stored
     under the NFC name.
   - **NFC/NFD collision:** both variants in one directory are both excluded with
     `NORMALIZED_NAME_COLLISION`, the same happens for colliding directory names, and the report
     is still complete.
3. Synthetic PDF (built in-test with stdlib PDF objects: one Type1 font for ASCII, one Type0 font
   with a ToUnicode CMap for Vietnamese) gives per-page text with correct 1-based pages. Empty
   pages are listed. An image-only or empty PDF gives `NO_TEXT`. A one-page PDF reading "OK" is
   `parsed`, not `NO_TEXT`. A PDF that only produces U+FFFD gives `NO_TEXT` plus
   `PDF_UNMAPPED_GLYPHS`.
4. Synthetic DOCX (python-docx) with headings, paragraphs, a table and a nested table gives
   blocks in body order, table text, heading levels and `heading_path` on chunks.
   - A fixture with `w:ins` and `w:del` runs verifies that insertions are present and deletions
     absent, with `DOCX_TRACKED_CHANGES`.
   - A fixture with header and footer text verifies that the text is absent, with
     `DOCX_HEADER_FOOTER_OMITTED`.
5. TXT in UTF-8, UTF-8 with BOM, UTF-16 LE/BE with BOM, cp1258 (decomposed tones become NFC) and
   cp1252 are decoded as documented. NUL without a BOM gives `BINARY_TEXT_FILE`.
6. Normalizer: the §5.4 invariants hold, including exact spans, separators, NFC, no lone
   surrogates and idempotence. Removing a soft hyphen between a base letter and a combining mark
   still yields NFC.
7. Chunker: every guarantee in §8.2 holds over a fixed-seed corpus of 200 generated documents,
   including Vietnamese, long runs without spaces, many short lines and tables. Dedicated
   pathological cases each finish within a bounded number of iterations, asserted by counting
   them:
   - 10,000 combining marks on one base letter;
   - a 2 MB string without whitespace;
   - only whitespace;
   - only `\n`;
   - emoji ZWJ sequences.
8. Golden tests, one fixture per file type, pin:
   - the `pipeline_fingerprint` string, with library versions injected as fixed test values so the
     goldens do not change on an upgrade;
   - the chunk count and every `chunk_id` and `text_sha256`.

   A separate test recomputes one `chunk_id` from the documented serialization (§8.4), written
   independently in the test, and asserts equality.
9. `ingest_file` maps every `IngestionError` class to the right `status` and `code` and never
   raises one. `RootRejected` raised during `ingest_file` or `discover` propagates; it is never
   turned into a per-file result.

### 13.2 Security regression tests (each must fail if the matching control is removed)
| Case | Expected |
|---|---|
| `../../Windows/win.ini`, `..%2f` (literal), `a/../../x` | `OUTSIDE_ROOT` |
| `\\server\share\x`, `//server/x`, `\\?\C:\x`, `\\.\PhysicalDrive0`, `\??\C:\x` | `UNC_OR_DEVICE_PATH` |
| `C:\Windows\win.ini`, `C:x`, `/etc/passwd` | `INVALID_PATH` |
| `note.txt:secret`, `note.txt::$DATA` (a real ADS created on the temporary NTFS directory) | `ALTERNATE_DATA_STREAM` |
| `CON`, `nul.txt`, `COM1.pdf`, `lpt9.docx`, `CONIN$` | `RESERVED_NAME` |
| `secret.txt.`, `dir /a.txt` | `INVALID_PATH` |
| D10: hidden-attribute file, system-attribute directory, `.git/` directory, `.env.txt`, `~$a.docx`, `x.tmp`, `Thumbs.db`, in discovery **and** via direct `open_validated` (including a hidden *parent directory* of a visible file) | skipped in discovery; `EXCLUDED_NAME` on direct read |
| Root on FAT32/exFAT, CD-ROM, RAM disk, unknown drive type, mounted-folder volume; `st_ino == 0` (all mocked) | `ROOT_REJECTED` |
| Protected locations: `data_dir` not yet created; a repository root that is not a source checkout (`None`); a canonicalization failure (mocked) | checks applied; the failure rejects every root |
| Overlap test differing only by case (`D:\Data` vs `d:\data\x`) | rejected (case-insensitive refusal rule) |
| Entry limit reached in the middle of a directory; depth limit; file limit; sub-directory raising `PermissionError` | `complete=False` with the matching reason; entries examined never exceed the limit; a simulated M3 reconciliation helper refuses to mark deletions |
| Root made unreadable, deleted, or swapped between `discover` and `ingest_file` | `RootRejected` propagates out of both functions |
| File unreadable (`PermissionError` on the component walk or the open) | `PERMISSION_DENIED`, per file |
| Junction inside the root pointing outside (no privilege needed) | discovery skips it with `REPARSE_POINT`; a direct `open_validated` gives `LINK_OR_REPARSE_POINT` |
| Junction pointing to another folder *inside* the root | refused as well (no links inside roots) |
| File symlink to outside | `LINK_OR_REPARSE_POINT` (**skipped on Windows without the symlink privilege**; reported) |
| Hard link to an outside file | `HARD_LINK` |
| Directory named `x.pdf` | `NOT_REGULAR_FILE` |
| Root equal to, containing or inside `data_dir`, the repository or the venv; overlapping roots; drive root; mapped network drive / `subst` to a share / UNC canonical form (mocked `GetDriveTypeW`) | `ROOT_REJECTED` |
| Root renamed and replaced by another folder of the same name after startup; root deleted | `ROOT_CHANGED` / `ROOT_UNAVAILABLE`, job-level, nothing marked deleted |
| Requested name differing from the final path only by case, by an 8.3 alias or by NFC/NFD form | rejected by the ordinal final-path comparison |
| Final path in an unexpected form, or a failing `GetFinalPathNameByHandleW` (mocked) | `OUTSIDE_ROOT` (fail closed) |
| Hard link created to a file inside the root (D3) | `HARD_LINK` |
| Attributes with OFFLINE or RECALL bits (mocked `stat`) | `CLOUD_PLACEHOLDER` |
| Simulated swap: a component replaced by a junction between the walk and the open (test hook) | final-path check gives `OUTSIDE_ROOT` |
| File grows during the read; file truncated during the read; identity changes between the `lstat` and the handle (test hooks) | `FILE_CHANGED`; bytes read never exceed `st_size + 1` (asserted with a counting reader) |
| `D:\Docs` approved, `D:\Docs2\x` requested via an absolute path | refused (component containment) |
| Zip with 10 MiB of zeros under a 1 MiB test limit; too many entries; encrypted member; missing `word/document.xml` | `ZIP_LIMIT` / `CORRUPT_DOCUMENT` |
| OLE-magic `.docx` | `LEGACY_OR_ENCRYPTED_OFFICE` |
| RC4-40 and RC4-128 PDF with a non-empty user password (built with pypdf) | `ENCRYPTED` |
| RC4-40 and RC4-128 PDF with an empty user password | parsed; identical blocks with and without an AES provider |
| AES-128 (`/V 4`, `/AESV2`), AES-256-R5 and AES-256 (`/V 5`, `/AESV3`) PDFs with an **empty** user password; a hand-built `/V 4` dictionary with `/CFM /V2`; a non-`/Standard` filter; malformed `/V`, `/R` or `/Length` | `ENCRYPTED_UNSUPPORTED`, no unhandled exception, no page text produced |
| The encryption rows above, run **twice**: in-process with `cryptography` present, and in a child test process whose import hook blocks `cryptography` and `Crypto` before pypdf is imported (pypdf uses its fallback provider) | identical status and error codes in both runs; `DependencyError` never escapes |
| Hand-built encrypted PDFs, where no AES provider is needed to *build* the fixture | same results as the writer-built fixtures |
| Parsing with `subprocess.Popen` and `os.startfile` patched to fail the test; `get_configuration()` observed inside parsing | no process started; `jbig2dec_binary is None` |
| A PDF whose compressed cross-reference stream exceeds a **test-lowered** `zlib_maximum_output_length`, passed through the same scope | fails during `PdfReader` construction with `CORRUPT_DOCUMENT`, which proves the scope covers `__init__`; outside the scope the configuration is the default again |
| A deprecated pypdf module constant mutated during the test | does not change the scoped limits (`disable_legacy_handling`) |
| DOCX with runs in `w:ins`, `w:ins` inside `w:hyperlink`, `w:moveTo`, `w:del`/`w:delText` and `w:moveFrom` | insertions and moves-to present in order; deletions and moves-from absent; `DOCX_TRACKED_CHANGES` |
| DOCX with a body-level `w:sdt`, an inline `w:sdt`, nested `w:sdt` inside a table cell, and a `w:showingPlcHdr` control | content-control text present in order; placeholder text absent; no extra warning |
| DOCX with container nesting deeper than 64 levels | `CORRUPT_DOCUMENT` |
| DOCX with header and footer text, default and first-page | text absent; `DOCX_HEADER_FOOTER_OMITTED`; the package part list is identical before and after parsing |
| DOCX parts with a malformed internal entity, nested internal entities, or a `SYSTEM` file entity | `CORRUPT_DOCUMENT` or entities left unexpanded; never a crash, never the file's contents |
| DOCX with an external image relationship or `altChunk`, run with sockets blocked | no network attempt |
| `pipeline_fingerprint` with mocked `pypdf`, `python-docx`, `lxml` or libxml2 versions, or a changed encryption-policy id or `pypdf_config` override | a different fingerprint for each change |
| Same bytes with a changed chunk size, a changed version constant or a mocked library version | different `pipeline_fingerprint` and chunk ids; same settings give identical ids |
| Owner-password-only PDF | parsed |
| PDF with more pages than a test limit of 3 | `TOO_MANY_PAGES` |
| Truncated PDF or DOCX bytes; random bytes with a `.pdf` extension | `CORRUPT_DOCUMENT` |
| Error messages, `str()`/`repr()` of errors, their `__cause__`/`__context__`, and log records (`caplog`, all loggers, `DEBUG`) for every failing case | contain no fixture text, no file name, no temporary path and no library message |

### 13.3 Quality gates
- `pytest --cov=localmind.ingestion --cov-report=term-missing --cov-fail-under=80` (`pytest-cov` is
  already a dev dependency). The target is **≥ 90 %** for `path_guard.py` and `chunker.py`.
- The full suite (`pytest`, `npm test`), `ruff check .`, `mypy src` (strict) and
  `git diff --check` stay green. Gate A and B tests are unchanged.
- Windows-only tests use `pytest.mark.skipif(sys.platform != "win32")`. Privilege-dependent tests
  skip at runtime with a reason. Each report lists every skipped test.
- Tests do no network I/O, use no Ollama, touch only temporary directories and never use real
  documents.
- **Coverage is not assurance.** Statement coverage only shows that a line ran. Behavioural
  assurance comes from the specific security regression rows (§13.2), the differential fuzzing
  done in the reviews (1,500 PDF inputs for F-4; 1,500 documents for the chunker against an
  independent reference), independent golden recomputation, and the failure-mode tests. A module
  at 100 % can still miss a case that no test expresses.
- **Measured at `b362a97` (2026-12-10):** full Python suite 845 passed, 1 skipped; ingestion 593
  passed, 1 skipped (Windows file-symlink privilege not granted); `localmind.ingestion` coverage 97 %
  (`pipeline.py` and `chunker.py` 100 %, `path_guard.py` and `discovery.py` 94 %, `pdf.py` 99 %,
  `docx.py` and `txt.py` 100 %); ruff, strict mypy and `git diff --check` clean.
- **Final, at `06d8abf` (M2.5, 2026-12-10):** full Python suite **855 passed, 1 skipped**;
  ingestion **603 passed, 1 skipped** (the same Windows file-symlink test); `localmind.ingestion`
  coverage **97 %** (1,416 statements, 38 missed), with the same per-module figures; ruff, strict
  mypy (32 files) and `git diff --check` clean. Frontend unchanged since `f087adb`. M2.5 added a
  pipeline-level PDF `NO_TEXT` warning test, real-file handle-lifecycle tests, the remaining
  malformed UTF-16 BOM cases, and a `discover` → `ingest_file` end-to-end test over a synthetic
  root (`test_end_to_end.py`) that is run twice for repeatability.
- **Uncovered lines that remain:** `pdf.py` line 46 (the import-time branch for a changed pypdf
  crypto-provider layout), Windows and POSIX fallbacks and rare `OSError` branches in
  `path_guard.py`, `discovery.py` and `_winfs.py`. They are reached only through unusual operating
  system failures or library changes, and are reviewed rather than tested.

---

## 14. Implementation assignments

Each part is executed sequentially in `D:\LocalMind-Codex-M23` (branch `agent/codex-m2-m3`) by
the backend agent once the owner authorizes it. Claude reviews the diff and re-runs the gates
between parts. There are no commits without owner approval.

### M2.2 — Foundations, PathGuard, FileDiscovery (no new dependencies)
- **Owns:**
  - `src/localmind/ingestion/{__init__,errors,models,path_guard,_winfs,discovery}.py`;
  - additions to `src/localmind/config.py` (the §5.1 settings plus the root checks in §6.1);
  - `tests/unit/ingestion/{conftest,test_path_guard,test_path_guard_windows,test_discovery}.py`;
  - new settings rows in `tests/unit/test_config.py`;
  - `LOCALMIND_` names in `tests/conftest.py` `ENV_VARS`.
- **Must not touch:** `api/`, `services/`, `storage/`, `llm/`, `frontend/`, `pyproject.toml`
  dependencies, `tools/`.
- **Depends on:** D3, D4 (deferred: `os.open` plus handle checks), D6, D7 and D10, all decided.
  It does not need D1 code, D5 or D8. **No blockers.**
- **Also owns** the `ProtectedLocations` construction helper in `config.py`, the
  `pipeline_fingerprint()` signature in `models.py` (implemented in M2.4), and the `_winfs.py`
  wrappers for `GetFinalPathNameByHandleW`, `GetDriveTypeW`, `GetVolumePathNameW` and
  `GetVolumeInformationW`.
- **Done when:** every §13.2 row for paths, links, roots and discovery passes; coverage of
  `path_guard.py` + `discovery.py` is at least 90 %; all repository gates are green; the skipped
  tests are listed.
- **Stop and report if:**
  - `GetFinalPathNameByHandleW`, `GetDriveTypeW`, `GetVolumePathNameW` or `GetVolumeInformationW`
    cannot be called reliably through ctypes;
  - the test machine's temporary directory is not on NTFS or ReFS. Report this; never weaken
    check 5 of §6.1 to make tests pass;
  - a security case cannot be tested without admin rights and has no substitute test;
  - any change outside the owned files seems necessary;
  - a test group still fails after two attempts.

### M2.3 — Normalization and parsers
- **Owns:**
  - `src/localmind/ingestion/normalize.py`;
  - `src/localmind/ingestion/parsers/{__init__,pdf,docx,txt}.py`;
  - `tests/unit/ingestion/{builders,test_normalize,test_parser_pdf,test_parser_docx,test_parser_txt}.py`;
  - the dependency lines in `pyproject.toml` (exact pins approved by the owner).
- **Depends on:** M2.2 merged into the working branch; the D8 pins approved and installed by the
  owner (**done in M2.3a**: pypdf 7.2.0, python-docx 1.2.0, lxml 6.2.1, §9.1). D5 is decided (headers and footers not extracted, warning
  recorded). Parser tests run **in-process on synthetic fixtures only** (D1).
- **Done when:** the §13.1 items 3–5 and the parser rows of §13.2 pass; parser coverage is at
  least 85 %; the gates are green.
- **Stop and report if:**
  - dependency installation is not approved: implement `txt.py` and `normalize.py` only and stop;
  - any test would need a real (non-synthetic) document;
  - the venv's Python has no compatible lxml wheel;
  - pypdf lacks the expected decompression limits in the pinned version;
  - a test group still fails after two attempts.

### M2.4 — Chunker, pipeline, documentation

**Status (2026-12-10):** T1 `9b9e6d0`, T2 `383cdf7`, T3 `b362a97` and T4 `621ec74` are
integrated. The final synthetic acceptance (M2.5) is integrated in `06d8abf` (TASKS.md).
Documentation updates landed in DESIGN_M2, ARCHITECTURE, TASKS, README and `.env.example`.
- **Owns:**
  - `src/localmind/ingestion/{chunker,pipeline}.py`;
  - `tests/unit/ingestion/{test_chunker,test_pipeline}.py`;
  - documentation updates: ARCHITECTURE §3, §7, §8, §9; the TASKS M2 checklist;
    `.env.example` (new settings); README (supported formats and limits).
- **Depends on:** M2.2 and M2.3. The pipeline is exercised only on synthetic fixtures. Running
  `ingest_file` on a configured real directory is **forbidden** until both of these hold:
  - the D1 bounded subprocess boundary exists (M2 → M3 transition);
  - the residual open-time and reparse risks of §6.4 have been reassessed under D4.
- **Done when:** §13.1 items 6–8 pass; the golden fixtures are pinned; coverage of the whole
  `localmind.ingestion` package is at least 80 %; the full gate is green; the docs match the code.
- **Stop and report if:**
  - the determinism or golden tests are flaky across two consecutive runs;
  - a guarantee in §8.2 cannot be met without changing a version contract;
  - any work starts touching embeddings, Chroma, SQLite schemas, routes or the frontend
    (that is M3);
  - a test group still fails after two attempts.

---

## 15. Learning notes and CV keywords

**Learning notes**
- *Why canonicalization alone is not enough:* `realpath()` answers "where does this path point
  **now**". The question that matters is "what did I **open**", so this design asks the handle
  itself (`GetFinalPathNameByHandleW`). That turns most path-substitution races into a detectable
  mismatch, but not all of them: the open itself can still have side effects (§6.4).
- *Windows path aliases:* trailing dots and spaces, 8.3 short names, case-insensitivity, `\\?\`
  prefixes and ADS mean string comparison of paths is unsafe. Grant access only on an exact,
  component-wise match of OS-produced final paths; refuse configuration on any case-insensitive overlap.
- *Zip bombs:* trust a ZIP member's declared size only because the reader enforces it. Check the
  ratios before decompressing anything.
- *Determinism as a feature:* stable chunk ids plus an explicit `pipeline_version` make
  incremental re-indexing correct and citations verifiable. Any hidden source of nondeterminism,
  such as locale, filesystem enumeration order or a heuristic charset detector, breaks both.
- *Unicode for Vietnamese:* cp1258 stores tones as combining marks, so NFC normalization must
  happen after decoding, and a hard cut must never separate a base letter from its mark.
- *Timeouts need processes:* Python threads cannot be killed, so CPU-bound parser bombs are
  bounded only by process isolation.

**CV keywords:** secure file ingestion, path traversal prevention, Windows reparse points /
junctions / NTFS ADS, TOCTOU mitigation, handle-based validation (`GetFinalPathNameByHandleW`),
zip-bomb and decompression-bomb defence, STRIDE threat modelling, deterministic text chunking,
content-addressed identifiers, RAG data provenance and citations, Unicode normalization (NFC,
Vietnamese cp1258), PDF/DOCX text extraction (pypdf, python-docx), property-based testing,
fail-closed design, typed error taxonomy, Python `mypy --strict`, security regression testing.

---

## 16. Decisions

All design decisions are settled (amendment 2, 2026-12-08). **No open design decision blocks
M2.2.** The exact dependency pins were approved in M2.3a (§9.1).

| # | Decision | Owner ruling |
|---|---|---|
| D1 | Parser subprocess isolation | **Approved with conditions.** No subprocess code in M2.2. Synthetic parser tests may run in-process in M2.3. Parser execution must be bounded before any real document is processed, and the boundary is integrated no later than the M2 → M3 production-ingestion transition. A timeout is neither a memory limit nor a security sandbox (§10). |
| D2 | `cryptography` for AES PDFs | **Not a project dependency** (amended in M2.3a, P-1). The copy already present in the owner's `.venv` is kept and is not removed. AES and every other scheme outside the explicit RC4 subset are rejected deterministically with `ENCRYPTED_UNSUPPORTED`, whether or not an AES provider is installed. A password-protected supported PDF gives `ENCRYPTED` (§7.1). |
| D3 | Files with multiple hard links | **Approved:** rejected (`HARD_LINK`). |
| D4 | `CreateFileW(FILE_FLAG_OPEN_REPARSE_POINT)` instead of `os.open` | **Deferred** for the synthetic-fixture MVP. Keep `os.open` plus handle-based validation (§6.3). Neither guaranteed containment nor a complete filesystem sandbox is claimed (§6.4). The residual open-time and reparse risks (§6.4, T2/T3) **must be reassessed before real document ingestion**. |
| D5 | DOCX headers and footers | **Not extracted in M2.** When omitted header or footer text is detected, the warning `DOCX_HEADER_FOOTER_OMITTED` is kept in `ParsedDocument.warnings` (§7.2). |
| D6 | Root restrictions | **Approved.** Reject overlapping roots, drive roots, roots that are, contain or lie inside the repository, the data directory or the venv, and remote or network-backed roots. Unsupported volume and filesystem types are rejected, never silently followed (§6.1). |
| D7 | Chunk ids | **Approved:** deterministic content-hash ids plus pipeline versioning (§8.4). |
| D8 | Dependencies and Python | **Approved in principle.** Keep Python 3.13.3 and preserve `>=3.12` compatibility. pypdf and python-docx are approved in principle, with python-docx 1.2.0 an acceptable candidate and lxml cp313 Windows wheels available. The pypdf `<7` cap is withdrawn. **Exact pins approved in M2.3a:** `pypdf==7.2.0`, `python-docx==1.2.0`, `lxml==6.2.1`, installed by the owner from hash-verified PyPI wheels (§9.1). |
| D9 | Chunking defaults | **Approved:** 1,000 characters, 150 overlap, and chunks never cross PDF pages. |
| D10 | Excluded entries | **Approved.** Hidden or system files, dot-names and temporary files are rejected in discovery **and** in direct validated reads, and the same filtering applies to directory components (§5.3, §6.2, §6.3). |

### 16.1 Gates before real document ingestion (carried forward)
1. The D1 bounded parser subprocess boundary is integrated.
2. The D4 residual open-time and reparse risks are reassessed.
3. The exact dependency pins are approved (D8). **Satisfied in M2.3a** (§9.1). The libxml2
   backport question (§9.1, uncertainty 1) is reassessed together with gate 2.
4. M3 enforces "no deletion reconciliation from incomplete discovery or `RootRejected`" with tests.

### 16.2 Deferred decisions for M2.4 (approved in principle, M2.3c review)

| # | Decision | Ruling |
|---|---|---|
| F-3 | Keep `PDF_UNMAPPED_GLYPHS` when a PDF ends as `NO_TEXT` | **Resolved in M2.4-T1 (`9b9e6d0`)** via `NoExtractableText.warnings` and `IngestionResult.warnings` (§5.6, §5.7). Original ruling: **Approved in principle; implement in M2.4.** §13.1 item 3 is currently met only in part. `parse()` records the warning on `RawDocument`, but `NoExtractableText` and `IngestionResult` cannot carry it, so `parse_pdf` loses it. M2.4 adds `warnings: tuple[str, ...] = ()` to `NoExtractableText` and a `warnings` field to `IngestionResult`, only after reviewing downstream compatibility (M3 storage, API contract). No code change in M2.3. |
| F-4 | Separate encryption failures from codec or dependency failures | **Resolved in M2.4-T1 (`9b9e6d0`)** by classifying `DependencyError` by origin module (§7.1); existing codes kept, semantic limitation documented. Original ruling: **Approved in principle; implement in M2.4, subject to review.** Under the existing contract, a `DependencyError` raised *after* encryption classification succeeded (unencrypted, or the supported RC4 subset) gives `CORRUPT_DOCUMENT`. A `DependencyError` during construction keeps `ENCRYPTED_UNSUPPORTED`. **Technical debt:** `CORRUPT_DOCUMENT` overstates the cause for a valid PDF that uses an unavailable decoder. A dedicated code needs an approved contract change. |
| F-5 | Process-wide pypdf logging | **Documented** in §7 (Logging). No code change. |
| A6/F-3 (D-5) | DOCX omission warnings on `NO_TEXT` | **Resolved in M2.4-T1** with the shared mechanism. Original ruling: Same limitation as F-3: the five `DOCX_*` warnings are recorded on `RawDocument` but lost when normalization raises `NO_TEXT`. **M2.4 contract:** PDF and DOCX warnings on `NO_TEXT` must be preserved through one shared mechanism (the same `NoExtractableText` / `IngestionResult` change as F-3), not per parser. Deferred in M2.3d-2 by decision. |
| R-1 | TXT parse time near `max_txt_bytes` | **Still open; optimization deferred by owner decision (M2.4).** Original note: **Technical debt (M2.3b review).** A 20 MiB synthetic TXT takes about 7–14 s. `TOO_MUCH_TEXT` does not stop work early, because the per-line `normalize_text` cost dominates. Review in M2.4. No change to the public limits. |
| R-2 | `txt.py` imports the private `normalize._unify_newlines` | **Resolved in M2.4-T1:** public `unify_newlines`, no behaviour change. Original note: **Technical debt.** Expose a supported internal helper, or document the coupling. No behaviour change. |
| R-3 | Malformed BOM payload → `CORRUPT_DOCUMENT` | **Recorded in §7.3 (M2.4-T4)**; the remaining UTF-16 cases were added in M2.5 (`06d8abf`). Original note: **Behaviour already in place (M2.3b).** A UTF-8 or UTF-16 BOM whose payload does not decode gives `CORRUPT_DOCUMENT`, not `BINARY_TEXT_FILE`. Record this in §7.3 in M2.4. |
| H-0 | DOCX `Title` → `heading_level = 0` | **Accepted (M2.3d-2).** M2.4 must check it as `is not None`, never by truthiness, in the chunker `heading_path` and in M3 storage and serialization. **Chunker part implemented in M2.4-T2 (§8.2.1); M3 storage and serialization remain an M3 requirement (§16.3).** |

### 16.3 Mandatory M3 requirements and M2.4 alignment record

These are **requirements for M3**, not implemented M2 features.
1. **Unicode validation before persistence.** An in-memory failure result may carry a `rel_path`
   or `path_key` with unpaired surrogates (invalid-path failures, §6.5). M3 must validate
   Unicode before any SQLite write, JSON serialization or HTTP response, and must not assume
   these strings are encodable.
2. **Invalid-path failures** are recorded, if at all, with safe diagnostic metadata: the
   `path_ref`, the error code and the fixed safe message. A diagnostic `path_ref` is never a
   successful document identity, and invalid-path identities never enter successful indexing
   records.
3. **No escaped paths for access.** A sanitized or escaped path is never used to authorize or
   perform filesystem access. Access always goes through `ingest_file` / `open_validated` with a
   `rel_path` produced by discovery.
4. **Deletion reconciliation** never includes rejected or invalid-path identities as valid
   discovered files, and never runs after an incomplete discovery or a `RootRejected` (gate 4,
   §16.1).
5. **Retry and invalidation** of `failed` and `no_text` records are defined separately from
   successful indexing. Retryable codes (`NOT_FOUND`, `PERMISSION_DENIED`, `FILE_CHANGED`,
   `PARSE_TIMEOUT`) may be retried; `FILE_CHANGED` at most once per job (§11). A stored
   `failed`/`no_text` result does not skip a later attempt the way a matching
   `source_sha256` + `pipeline_fingerprint` skips a parsed document.
6. **`INTERNAL_ERROR`** is produced only by M3's per-file safety net, logging only the exception
   class name. `ingest_file` lets unexpected exceptions propagate.
7. **H-0 in storage.** `heading_level = 0` and `heading_path` entries are stored and serialized
   with `is not None` semantics.
8. **Settings → `IngestionLimits`.** `LOCALMIND_CHUNK_SIZE`, `LOCALMIND_CHUNK_OVERLAP`,
   `LOCALMIND_MAX_FILE_MB`, `LOCALMIND_MAX_PDF_PAGES` and `LOCALMIND_MAX_DISCOVERY_FILES` are
   parsed and validated by `config.py` but **not yet connected** to ingestion. M3 builds
   `IngestionLimits` from `Settings` and passes the **same** limits to `PathGuard` and
   `ingest_file`.
9. **API contract.** Document `warnings` for `no_text` documents and the opaque `chunk_id`
   format in API_CONTRACT (M3/M4).

**Alignment record (M2.4-T4).** The following text was corrected to match the code:
- §4: `ValidatedFile` is in `path_guard.py`; the parsers package has no registry object.
- §5.4–§5.7: `heading_level` 0, the actual `chunk_document` / `chunk_id`, `IngestionResult.warnings`,
  the `ingest_file` orchestration and stage matrix, the optional `safe_message`, and
  `NoExtractableText.warnings` / `KNOWN_WARNINGS`.
- §6.2, §6.3, §6.5: check precedence, handle closure, and the `surrogatepass` `path_ref`.
- §7.1: the F-4 rule and the complete `CORRUPT_DOCUMENT` exception list.
- §7.2: D-5 resolved. §7.3: R-2 and R-3 recorded.
- §8.2.1 and §8.4: the implemented chunking rules, heading policy and fingerprint details.
