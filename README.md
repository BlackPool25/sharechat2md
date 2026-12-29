<p align="center">
  <img src="assets/banner.svg" alt="sharechat2md — chat bubbles becoming a Markdown document" width="100%">
</p>

<p align="center">
  <img src="assets/logo.svg" alt="" width="96">
</p>

<h1 align="center">sharechat2md</h1>

<p align="center">
  <strong>Public ChatGPT · Claude · Gemini share links → Markdown</strong><br>
  User/Assistant conversation in order, including images, audio, uploaded<br>
  files and artifacts. No browser, no login, no third-party dependencies.
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/dependencies-none-brightgreen" alt="Dependencies: none (stdlib only)">
  <img src="https://img.shields.io/badge/providers-ChatGPT%20%C2%B7%20Claude%20%C2%B7%20Gemini-orange" alt="Providers: ChatGPT, Claude, Gemini">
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
  <a href="docs/providers.md">Provider docs</a>
</p>

---

## Quick start

One Python file, standard library only — nothing to install besides Python 3.10+.

```bash
git clone https://github.com/BlackPool25/sharechat2md.git
ln -s "$PWD/sharechat2md/sharechat2md.py" ~/.local/bin/sharechat2md   # or copy the single file anywhere on your PATH

sharechat2md "https://chatgpt.com/share/feacac46-4201-48c5-9fb6-e3109475c8c8"
# wrote paris-trip-deals-inquiry.md

sharechat2md "https://claude.ai/share/5272a816-2ff1-4095-9c21-8ed0e987db2c"
sharechat2md "https://gemini.google.com/share/36f093432fc9" --download-assets
sharechat2md "https://share.gemini.google/yHeFsYR8YOOc" -o piano.md
sharechat2md "https://chatgpt.com/share/…" --format json --pretty -o chat.json
```

Give it links and it writes one auto-named Markdown file per chat — title-slugged,
never overwriting an existing file (`chat.md`, `chat-2.md`, …). Use `-o` for an
exact path, `-o -` for stdout.

## Features

- **All three providers, link in → Markdown out** — ChatGPT, Claude, Gemini,
  including every Gemini link shape (`gemini.google.com/share/…`,
  `share.gemini.google/<token>`, `g.co/gemini/share/<id>`).
- **The full visible conversation** — User and Assistant turns in order,
  timestamps/models where the provider exposes them, code fences and tables
  preserved, ChatGPT citation refs resolved to real links.
- **Visualisations & media preserved** — generated charts/images (Gemini
  placeholders are replaced with the real image URLs), user-uploaded images,
  audio (voice notes/recordings, embedded as audio attachments) and files, ChatGPT generated
  downloads, and Claude artifacts / created files as fenced code blocks.
- **Local asset downloads** — `--download-assets` downloads http(s) media into
  `<chat>_assets/` and rewrites the Markdown to local paths; embedded data-URI
  images are always saved as files when writing to disk.
- **No browser, no login, no keys** — reads the same undocumented JSON endpoints
  the share pages use, endpoint-first with an HTML fallback for ChatGPT.
- **Visible conversation only** — system/tool/reasoning traffic and regenerated
  alternate branches are excluded; unknown block types degrade to a visible
  placeholder note instead of crashing or silently vanishing.
- **Batch & scriptable** — multiple URLs per run, Markdown or normalized JSON,
  meaningful exit codes (0 ok, 2 on fetch/parse errors).

## Provider support

| Capability | ChatGPT | Claude | Gemini |
|---|:---:|:---:|:---:|
| User / Assistant text & code | ✅ | ✅ | ✅ |
| Tables, links, citations | ✅ | ✅ | ✅ |
| Generated images (charts, image gen) | ✅¹ | — | ✅ |
| User-uploaded images | ✅¹ | ✅ | ✅ |
| Audio uploads (voice) | ✅¹ | ✅ | ✅ |
| Uploaded documents/files (incl. extracted text) | ✅¹ | ✅ | ✅ |
| Generated files (`/mnt/data/…`, present-files) | ✅¹ | ✅¹ | — |
| Artifacts / created files as code | — | ✅² | — |
| Short links | — | — | ✅ |
| Offline HTML-page fallback | ✅ | — | — |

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
sharechat2md <url> [<url> ...] [-o PATH | -o -] [--format markdown|json] [--pretty] [--download-assets] [--timeout SECONDS]
```

| Option | Default | Description |
|---|---|---|
| `urls` | required | One or more public share links (see [Provider support](#provider-support)) |
| `-o, --output` | auto-named file | Exact output path (overwrites); `-o -` prints to stdout. Single-URL only |
| `--format` | `markdown` | `markdown` or normalized `json` (`service`, `title`, `messages[]` with `role/content/timestamp/model/attachments`) |
| `--pretty` | off | Pretty-print JSON |
| `--download-assets` | off | Download http(s) images/audio/files to `<name>_assets/` and link locally (parallel, with retries) |
| `--timeout` | `40` | Per-request timeout in seconds |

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

Implementation notes, payload shapes, and where to extend for new providers or
content types: [`docs/providers.md`](docs/providers.md).

## Limitations

- **Public links only.** Private, expired, workspace-restricted or login-walled
  shares fail with a clear error. Only export conversations you own or have
  permission to export, and check each provider's terms.
- **Unofficial endpoints.** All three providers use undocumented internal APIs
  that can change without notice; the tool is built to fail loudly (naming the
  missing structure) rather than emit a half-empty file.
- **Asset availability varies.** Payloads sometimes carry only provider asset
  references (ChatGPT `file-service://`/`sandbox:` refs, Claude `local:` files).
  Those are listed by name; downloading them needs the owner's account session.
- **Claude artifact source** is redacted in public snapshots (see matrix note ²).
- **Audio is preserved, not transcribed.** If the provider includes transcript
  text it is kept; otherwise the audio file/link is embedded for you to transcribe.
- **Rate limits / bot checks** may occasionally block requests (notably Claude
  from some networks). Re-running later or from another network usually works.

## Development

```bash
python3 -m unittest discover -s tests -v   # offline suite, no network
python3 -m py_compile sharechat2md.py
```

```
sharechat2md/
├── sharechat2md.py     # the whole tool — stdlib-only, single file
├── tests/              # offline parser/renderer/asset tests with synthetic fixtures
├── docs/
│   └── providers.md    # payload reference & extension guide
├── assets/             # logo + banner artwork
└── README.md
```

Contributions welcome — keep the tool dependency-free and single-file; add a
test beside any parser change (see [`docs/providers.md`](docs/providers.md)).

## License

MIT — see [`LICENSE`](LICENSE). Parsers adapted from
[hehee9/llm-shared-chat-extractor](https://github.com/hehee9/llm-shared-chat-extractor) (MIT, © gyugy).
Not affiliated with OpenAI, Anthropic, or Google.
