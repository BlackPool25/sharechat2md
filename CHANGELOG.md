# Changelog

All notable changes to sharechat2md are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versioning follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0] - 2026-12-29

First public release. Single-file, stdlib-only Python CLI (Windows/macOS/Linux)
converting public share links to Markdown or JSON.

### Providers
- ChatGPT (backend-api JSON, HTML turbo-stream fallback), Claude
  (`chat_snapshots` API), Gemini (`batchexecute ujx1Bf`, all short-link shapes),
  Grok (`share_links` API).

### Features
- Visible User/Assistant conversation with images, audio, files and artifacts;
  generated-file harvesting; Claude artifact/created-file code blocks.
- Numbered citations with per-message Sources lists (all providers; Grok
  inline citation cards included).
- Thinking/tool calls always preserved in JSON; `--include-thinking` /
  `--include-tools` render them in Markdown.
- Assets: `--download-assets` (parallel, retried) and `--embed-assets`
  (data URIs); data-URI attachments materialised to files.
- Offline: `--save-html` raw dumps and `--from-file` reparse; `capture`
  bookmarklet fallback for bot-walled links.
- Archive JSON: `schema_version`, `retrieved_at`, structured `findings[]`;
  `verify` and `inspect` subcommands.
- Extras: `--extract-code`, `--frontmatter`, `--output-dir`/`--title`,
  `--redact-secrets`, stdin URL lists, `-q`, `--timeout`, HTML/PDF twins via
  pandoc when installed.
- Robustness: retries with HTTP status, size caps and deadlines, atomic
  writes, symlink-safe naming, malformed-payload guards with fallbacks.

### Packaging
- `pyproject.toml` with console entry point; installable via
  `pip install git+https://github.com/BlackPool25/sharechat2md.git`,
  `uv tool install …`, or `pipx install …` on any OS with Python 3.10+.
