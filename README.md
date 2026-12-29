<p align="center">
  <img src="https://raw.githubusercontent.com/BlackPool25/sharechat2md/main/assets/banner.svg" alt="sharechat2md — chat bubbles becoming a Markdown document" width="100%">
</p>

<p align="center">
  <img src="https://raw.githubusercontent.com/BlackPool25/sharechat2md/main/assets/logo.svg" alt="" width="96">
</p>

<h1 align="center">sharechat2md</h1>

<p align="center">
  <strong>Public ChatGPT · Claude · Gemini · Grok share links → Markdown</strong><br>
  User/Assistant conversation in order, including images, audio, uploaded<br>
  files and artifacts. No browser, no login, no third-party dependencies.
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python 3.10+">
  <a href="https://pypi.org/project/sharechat2md/"><img src="https://img.shields.io/pypi/v/sharechat2md?logo=pypi&logoColor=white" alt="PyPI: sharechat2md"></a>
  <img src="https://img.shields.io/badge/dependencies-none-brightgreen" alt="Dependencies: none (stdlib only)">
  <img src="https://img.shields.io/badge/providers-ChatGPT%20%C2%B7%20Claude%20%C2%B7%20Gemini%20%C2%B7%20Grok-orange" alt="Providers: ChatGPT, Claude, Gemini, Grok">
  <img src="https://img.shields.io/badge/platform-Linux%20%C2%B7%20macOS%20%C2%B7%20Windows-lightgrey" alt="Platform: Linux, macOS, Windows">
  <a href="https://github.com/BlackPool25/sharechat2md/actions/workflows/tests.yml"><img src="https://github.com/BlackPool25/sharechat2md/actions/workflows/tests.yml/badge.svg" alt="Tests"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#features">Features</a> ·
  <a href="#provider-support">Support matrix</a> ·
  <a href="#usage">Usage</a> ·
  <a href="#example-output">Example output</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#limitations">Limitations</a> ·
  <a href="https://github.com/BlackPool25/sharechat2md/blob/main/docs/providers.md">Provider docs</a>
</p>

---

## Installation

Requires Python 3.10+. The tool itself is a single standard-library-only file —
no runtime dependencies on any platform.

```bash
# Recommended: isolated app install (Linux, macOS, Windows PowerShell alike)
pipx install sharechat2md
# or: uv tool install sharechat2md

# Or into the current venv / environment:
python -m pip install sharechat2md

# Alternatives: latest GitHub main, a pinned release tag, or a local clone
python -m pip install git+https://github.com/BlackPool25/sharechat2md.git@v1.0.0
git clone https://github.com/BlackPool25/sharechat2md.git && python -m pip install .
```

This puts a `sharechat2md` command on your PATH (`sharechat2md.exe` on Windows).
Upgrade with the same installer (`pipx upgrade sharechat2md`,
`uv tool upgrade sharechat2md`, or re-run the pip command) and uninstall with
`pipx uninstall sharechat2md` / `uv tool uninstall sharechat2md` / `pip uninstall sharechat2md`.
No-install alternative: copy `sharechat2md.py` anywhere and run it with Python 3.

## Quick start

```bash
sharechat2md "https://chatgpt.com/share/feacac46-4201-48c5-9fb6-e3109475c8c8"
# wrote paris-trip-deals-inquiry.md

sharechat2md "https://claude.ai/share/5272a816-2ff1-4095-9c21-8ed0e987db2c"
sharechat2md "https://gemini.google.com/share/36f093432fc9" --download-assets
sharechat2md "https://share.gemini.google/yHeFsYR8YOOc" -o piano.md
sharechat2md "https://grok.com/share/bGVnYWN5_3a0c9ebc-0b78-41d9-994b-656b234c5949"
sharechat2md "https://chatgpt.com/share/…" --format json --pretty -o chat.json
sharechat2md inspect "https://claude.ai/share/…"        # counts only, writes nothing
sharechat2md verify chat.json                           # check a JSON archive
sharechat2md capture                                    # bookmarklet fallback for bot-walled links
```

Give it links and it writes one auto-named Markdown file per chat — title-slugged,
never overwriting an existing file (`chat.md`, `chat-2.md`, …). Use `-o` for an
exact path, `-o -` for stdout.

## Features

- **Four providers, link in → Markdown out** — ChatGPT, Claude, Gemini, Grok,
  including every Gemini link shape (`gemini.google.com/share/…`,
  `share.gemini.google/<token>`, `g.co/gemini/share/<id>`).
- **The visible conversation** — User and Assistant turns in order,
  timestamps/models where exposed, code fences and tables preserved, web
  citations as numbered `[[n]]` refs with a per-message Sources list.
- **Visualisations & media preserved** — generated charts/images (Gemini
  placeholders are replaced with the real image URLs), user-uploaded images,
  audio (voice notes/recordings, embedded as audio attachments) and files, ChatGPT generated
  downloads, Grok generated images, and Claude artifacts / created files as fenced code blocks.
- **Local assets** — `--download-assets` downloads http(s) media (parallel,
  retried) into `<chat>_assets/` and rewrites links locally; `--embed-assets`
  inlines media as data URIs instead; embedded data-URI images are always
  saved as files when writing to disk.
- **Reasoning & tools on request** — thinking summaries and tool calls are
  always preserved in JSON (`thinking`, `tools`); `--include-thinking` /
  `--include-tools` render them in Markdown. Defaults stay readable.
- **Offline & archived** — `--save-html` dumps the raw payload, `--from-file`
  reparses it later with no network; JSON carries `schema_version`,
  `retrieved_at` and structured `findings[]`, checkable with `verify`.
- **No browser, no login, no keys** — reads the same undocumented JSON endpoints
  the share pages use, endpoint-first with fallbacks. When a link is
  bot-walled, `capture` receives the conversation from your own browser
  session via a bookmarklet (localhost listener, no automation).
- **Visible branch only** — system traffic and regenerated alternate branches
  are excluded; unknown block types degrade to a placeholder note and a
  finding, instead of crashing or silently vanishing.
- **Batch & scriptable** — multiple URLs per run (or stdin with `-`), Markdown
  or versioned JSON, `inspect` dry-runs, `--quiet`, retries on transient
  failures, exit 0/1, and extras: `--extract-code`, `--frontmatter`,
  `--output-dir`/`--title`, `--redact-secrets`, HTML/PDF twins via pandoc.

## Provider support

| Capability | ChatGPT | Claude | Gemini | Grok |
|---|:---:|:---:|:---:|:---:|
| User / Assistant text & code | ✅ | ✅ | ✅ | ✅ |
| Tables, links, citations | ✅ | ✅ | ✅ | ✅ |
| Generated images (charts, image gen) | ✅¹ | — | ✅ | ✅ |
| User-uploaded images | ✅¹ | ✅ | ✅ | ✅¹ |
| Audio uploads (voice) | ✅¹ | ✅ | ✅ | — |
| Uploaded documents/files (incl. extracted text) | ✅¹ | ✅ | ✅ | ✅¹ |
| Generated files (`/mnt/data/…`, present-files) | ✅¹ | ✅¹ | — | — |
| Artifacts / created files as code | — | ✅² | — | — |
| Reasoning summaries (JSON; `--include-thinking`) | ✅ | ✅ | best-effort³ | ✅ |
| Tool calls (JSON; `--include-tools`) | ✅ | ✅ | — | ✅ |
| Short links | — | — | ✅ | — |
| Offline reparse (`--from-file`) | ✅ | ✅ | ✅ | ✅ |
| Offline HTML-page fallback | ✅ | — | — | — |

³ Gemini thinking traces are taken from candidate field 11 when present; shape varies by model.

¹ Listed by name/asset reference when the share payload carries no public URL
(`file-service://`, `sandbox:/mnt/data/…`, `local:`) — see [Limitations](#limitations).
² Public snapshots redact created-file source; the artifact is then rendered as
an explicit note with its description instead of an empty code block.

## Example output

```markdown
# Paris Trip Deals Inquiry

> Source: https://chatgpt.com/share/feacac46-4201-48c5-9fb6-e3109475c8c8
> Service: ChatGPT
> Exported: 2026-12-29

## User

_2024-08-27T…_

I want to visit Paris with my wife next week. We'll stay there for 10 days…

## Assistant

Here is a flight option for your trip from Sydney to Paris:

| Price | Flight Info | Stopovers |
| ----- | ----------- | --------- |
| **$6850** | … | … |
```

With `--download-assets`, images and audio are saved next to the Markdown and
linked relatively, so the `.md` stays self-contained offline:

```markdown
![10355867955356646728.png](my-chat_assets/01-10355867955356646728.png)
```

## Usage

```
sharechat2md <url> [<url> ...] [-o PATH | -o -] [options]
sharechat2md inspect <url> [<url> ...]     # counts only, writes nothing
sharechat2md verify <archive.json> [...]   # validate JSON archives
sharechat2md capture [options]             # bookmarklet capture (see below)
```

| Option | Default | Description |
|---|---|---|
| `urls` | required | One or more public share links, or `-` to read URLs from stdin (see [Provider support](#provider-support)) |
| `-o, --output` | auto-named file | Exact output path (overwrites); `-o -` prints to stdout. Single-URL only |
| `--format` | `markdown` | `markdown` or versioned `json` (`schema_version`, `service`, `title`, `retrieved_at`, `messages[]` with `role/content/timestamp/model/attachments/sources/thinking/tools`, `findings[]`) |
| `--pretty` | off | Pretty-print JSON |
| `--download-assets` | off | Download http(s) images/audio/files to `<name>_assets/` and link locally (parallel, with retries) |
| `--embed-assets` | off | Embed http(s) media as data URIs instead (single self-contained file; wins over `--download-assets`) |
| `--include-thinking` | off | Render reasoning summaries as Thinking sections (always in JSON) |
| `--include-tools` | off | Render tool calls/results (always in JSON) |
| `--from-file PATH` | off | Reparse a saved payload (`--save-html` output) instead of fetching. Single URL only |
| `--save-html PATH` | off | Also save the raw primary payload to PATH for later `--from-file`. Single URL only |
| `--frontmatter` | off | Prepend YAML frontmatter to Markdown |
| `--output-dir DIR` | cwd | Directory for auto-named output (not with `-o`) |
| `--title TITLE` | conversation title | Override title/H1/filename slug. Single URL only |
| `--extract-code [--code-dir DIR]` | off | Write assistant code blocks and code tool inputs to snippet files |
| `--redact-secrets` | off | Redact credential-like strings before writing (heuristic; review freely) |
| `--html` / `--pdf` | off | Also write HTML/PDF twins via pandoc if installed |
| `--timeout SECONDS` | `40` | Per-request timeout |
| `-q, --quiet` | off | Suppress `wrote …` and batch summary |

**Subcommands:** `inspect` prints service/title/message/attachment/source/
finding counts without writing. `verify` validates JSON archives (schema
version, required fields, message/attachment/source shapes) and exits 1 on
any problem. `capture` prints a bookmarklet and listens on
`http://127.0.0.1:<port>/` for one browser-sent conversation — use it when a
provider bot-walls direct fetches; no browser is automated, the page's own
session fetches the JSON the share page itself loads.

Exit codes: `0` success · `1` one or more URLs failed (per-URL errors on stderr; batch runs continue past failures and print an `x/y succeeded` summary). Transient HTTP failures (429/5xx, timeouts) are retried automatically.

**File naming:** without `-o`, the file is `<title-slug>.md` (or `.json`) in the
current directory; collisions get `-2`, `-3`, … — existing files are never replaced.

## How it works

No rendered-DOM scraping and no headless browser — each provider is read through
the JSON its own share page loads, with fallbacks where they exist:

| Provider | Primary source | Fallback |
|---|---|---|
| ChatGPT | `GET chatgpt.com/backend-api/share/<id>` — walks the visible `linear_conversation` (or the `current_node` mapping branch when no linear list is served) | React-Router turbo-stream payload embedded in the share-page HTML |
| Claude | `GET claude.ai/api/chat_snapshots/<id>?rendering_mode=messages&render_all_tools=true` | — |
| Gemini | Share-page `WIZ_global_data` keys → `batchexecute` RPC `ujx1Bf` | Short links are redirect-resolved first |
| Grok | `GET grok.com/rest/app-chat/share_links/<id>` — keyed JSON; inline `grok:render` citations lifted to numbered refs, `steps` split into thinking/tools | `--from-file` JSON |

Saved payloads (`--save-html`) reparse through the same parsers with no
network (`--from-file`); anything a direct fetch cannot reach can alternatively
arrive via the `capture` bookmarklet from your own browser session.

Implementation notes, payload shapes, and where to extend for new providers or
content types: [`docs/providers.md`](https://github.com/BlackPool25/sharechat2md/blob/main/docs/providers.md).

## Limitations

- **Public links only.** Private, expired, workspace-restricted or login-walled
  shares fail with a clear error. Only export conversations you own or have
  permission to export, and check each provider's terms.
- **Unofficial endpoints.** All providers use undocumented internal APIs
  that can change without notice; the tool is built to fail loudly (naming the
  missing structure) rather than emit a half-empty file.
- **Asset availability varies.** Payloads sometimes carry only provider asset
  references (ChatGPT `file-service://`/`sandbox:` refs, Claude `local:` files).
  Those are listed by name; downloading them needs the owner's account session.
- **Claude artifact source** is redacted in public snapshots (see matrix note ²).
- **Audio is preserved, not transcribed.** If the provider includes transcript
  text it is kept; otherwise the audio file/link is embedded for you to transcribe.
- **Rate limits / bot checks** may occasionally block requests (notably Claude
  from some networks). Re-running later or from another network usually works;
  `capture` is the fallback when your browser session can see the chat but
  direct fetches cannot.
- **`capture` trust:** the listener binds `127.0.0.1` only, accepts one
  conversation, and expects the bookmarklet printed by the tool itself. Don't
  run other local processes against it while it waits.
- **`--embed-assets`** inlines media as data URIs (32 MiB per-asset cap) —
  Markdown files get large with audio/video. **`--redact-secrets`** is a
  pattern heuristic: it can miss novel credential shapes and can redact
  look-alike strings in code; review output before sharing either way.
- **HTML/PDF twins** need an external `pandoc` binary; without it the flags
  warn and skip. PDF output depends on your pandoc PDF engine.

## Development

```bash
python3 -m unittest discover -s tests -v   # offline suite, no network
python3 -m py_compile sharechat2md.py
uv build                                    # or: python -m build  → dist/ sdist + wheel
```

```
sharechat2md/
├── sharechat2md.py     # the whole tool — stdlib-only, single file
├── pyproject.toml      # packaging (pip/uv/pipx install, console entry point)
├── tests/              # offline parser/renderer/asset tests with synthetic fixtures
├── docs/
│   └── providers.md    # payload reference & extension guide
├── assets/             # logo + banner artwork
└── README.md
```

Contributions welcome — keep the tool dependency-free and single-file; add a
test beside any parser change (see [`docs/providers.md`](https://github.com/BlackPool25/sharechat2md/blob/main/docs/providers.md)).

## License

MIT — see [`LICENSE`](LICENSE). Parsers adapted from
[hehee9/llm-shared-chat-extractor](https://github.com/hehee9/llm-shared-chat-extractor) (MIT, © gyugy).
Not affiliated with OpenAI, Anthropic, Google, or xAI.
