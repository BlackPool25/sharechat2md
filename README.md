# sharechat2md

Public ChatGPT / Claude / Gemini share link → full-conversation Markdown.
User vs Assistant turns, in order, with the visuals and files a viewer actually
sees: uploaded/generated images, audio, files, and Claude artifacts/file
creations as fenced code. No browser, no login, no API key — Python stdlib only.

## Install

Already symlinked to `~/.local/bin/sharechat2md`. To reinstall elsewhere:

```bash
ln -s ~/projects/sharechat2md/sharechat2md.py ~/.local/bin/sharechat2md
```

## Usage

```bash
sharechat2md <url>                          # auto-named <title-slug>.md in cwd (never overwrites)
sharechat2md <url1> <url2>                  # several at once
sharechat2md <url> -o notes/chat.md         # explicit file (overwrites)
sharechat2md <url> -o -                     # markdown to stdout
sharechat2md <url> --format json --pretty   # normalized JSON
sharechat2md <url> --download-assets        # download http(s) attachments to <name>_assets/
```

Supported links: `chatgpt.com/share/<id>`, `claude.ai/share/<id>`,
`gemini.google.com/share/<id>`, `share.gemini.google/<token>`, `g.co/gemini/share/<id>`.

## How it reads each provider (endpoint-first, no scraping the rendered DOM)

- **ChatGPT** — `GET chatgpt.com/backend-api/share/<id>` JSON, walks the visible
  `linear_conversation` branch (regenerated siblings excluded). Falls back to the
  React-Router turbo-stream payload embedded in the share-page HTML.
- **Claude** — `GET claude.ai/api/chat_snapshots/<id>?rendering_mode=messages&render_all_tools=true`.
  Artifacts (`widget_code`) and created files (`file_text`) render as fenced code;
  public snapshots redact created-file source, which becomes an honest note.
- **Gemini** — share page `WIZ_global_data` → `batchexecute` RPC `ujx1Bf`.
  Generated-image placeholders (`image_generation_content/N`) are replaced with the
  real `lh3.googleusercontent` URLs found in the candidate payload.

## Scope / limits

- Visible conversation only: system/tool/reasoning traffic is skipped; unknown
  block types degrade to a placeholder note instead of crashing.
- Attachments without a public URL in the share payload (e.g. ChatGPT
  `file-service://` / `sandbox:/mnt/data/...` refs, Claude `local:` files) are
  listed by name/asset ref — they are not downloadable without the owner's login.
- Audio is preserved/linked (🎙️), not transcribed. Add an ASR pass if needed.
- All three providers use undocumented internal endpoints; when they change,
  the tool fails with a clear error naming the missing structure.

## Tests

```bash
python3 -m unittest discover -s tests -v   # offline, no network
```

Parsers adapted from [hehee9/llm-shared-chat-extractor](https://github.com/hehee9/llm-shared-chat-extractor) (MIT, see `LICENSE`).
