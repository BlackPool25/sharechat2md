# Provider payload reference

How `sharechat2md` reads each share page, the exact fields it relies on, where
it degrades gracefully, and where to extend it. All endpoints below are
undocumented internal APIs — expect drift, and prefer failing loudly over
emitting partial output (see "Failure philosophy").

## ChatGPT

**Primary:** `GET https://chatgpt.com/backend-api/share/{share_id}` → JSON.

Fields used:

- `title`, `default_model_slug`
- `linear_conversation[]` — the visible thread, already branch-resolved.
  Each entry: `{message: {author.role, channel, content{content_type, parts, text, language}, metadata, create_time, id}}`.
- `mapping` + `current_node` — fallback when `linear_conversation` is absent:
  walk `current_node` → `parent` chain, collecting nodes with a `message`.
  This excludes regenerated/edited sibling branches by construction.

Filtering rules (`_chatgpt_messages_from_linear`):

- Skip `metadata.is_visually_hidden_from_conversation` / `is_redacted`.
- `user` with `text`/`multimodal_text` → kept (even attachment-only).
- `assistant` kept when `channel ∈ {None, "final"}` (backend JSON uses `None`
  throughout; the HTML payload uses `"final"`) and content is
  `text`/`multimodal_text`, or `code` **only when `channel == "final"`** —
  backend assistant `code` nodes are intermediate interpreter calls.
- Intermediate `code` / `execution_output` nodes are not rendered, but file
  paths (`/mnt/data/…`) they reference are harvested and attached to the next
  assistant message as generated-file attachments.
- `metadata.content_references` are resolved into inline Markdown links
  (`_replace_chatgpt_references`).
- Message `parts`: strings are body text; dict parts with `text` are body
  text; dict parts with `asset_pointer` (`file-service://`, `sediment://`,
  or `http(s)://`) become attachments classified by `content_type`/extension.
  `metadata.attachments[]` (uploads: `id`, `name`, `mimeType`, `url`) merge in.
- `sandbox:/mnt/data/…` links in final text are preserved verbatim.

**Fallback:** the share-page HTML embeds a React-Router turbo-stream payload:
`streamController.enqueue("…")` chunks → indexed string table
(`_decode_react_router_table`) → `loaderData["routes/share.…"].serverResponse.data`,
which has the same shape as the backend JSON. If both paths fail, the error
names both causes.

## Claude

**Primary:** `GET https://claude.ai/api/chat_snapshots/{share_id}?rendering_mode=messages&render_all_tools=true`
→ JSON `{snapshot_name, conversation_uuid, chat_messages[]}`.

Per message: `sender` (`human`→User, `assistant`→Assistant), `created_at`,
`uuid`, `model?`, `content[]` blocks, `attachments[]`, `files[]`.

Block handling, in order:

- `text` → body ( `<think>…</think>` spans stripped ).
- `image` / `audio` / `document` / `file` → attachment from `source`
  (`data`+`media_type` becomes a `data:` URI; `url`; or `file_id` ref).
  Document blocks may carry `extracted_content`, kept as body text.
- `tool_use` — only output-producing tools render: inputs containing
  `widget_code` / `file_text` / `code` become `### <title/path>` + fenced code
  (language from path extension, React ⇒ `jsx`, markup ⇒ `html`).
  Empty code (public snapshots redact created-file source) becomes an
  explicit "source not included in the public share snapshot" note with the
  tool's `description`. All other tool calls are skipped.
- `tool_result` — only `local_resource` items render, as file attachments
  (`local:<uuid>` ref).
- Message-level `attachments[]`: `extracted_content` is user-supplied document
  text and is kept in the body under the file name; otherwise name/ref is
  recorded as an attachment. `files[]` (`file_id`/`url`) likewise.

Note: interim assistant text between tool calls **is** kept (it is visible on
the share page), unlike earlier heuristic versions that kept only post-tool text.

## Gemini

**Primary:** two-step.

1. `GET https://gemini.google.com/share/{share_id}` (short links
   `share.gemini.google/<token>` are redirect-resolved first; `g.co/gemini/share/<id>`
   canonicalises directly). Extract `cfb2h` (bl) and `FdrFJe` (f.sid) from the
   page's `WIZ_global_data`.
2. `POST https://gemini.google.com/_/BardChatUi/data/batchexecute?rpcids=ujx1Bf&…`
   with `f.req = [[[ujx1Bf, "[null,\"<id>\",[4]]", null, "generic"]]]` →
   `wrb.fr` row → JSPB payload: `root[1]` = turns, `root[2][1]` = title.

Turn shape: `[ [conv_id, turn_id], …, prompt, answer, timestamp? ]`.

- Prompt text: `prompt[0]` string items only (`_gemini_prompt_text`).
- Answer text: `answer[0][0]` candidate — `[response_id, [text…], …]`.
- Images/media: `_collect_media_urls` recursively finds
  `["name.png", "https://lh3.googleusercontent.…"]` sibling pairs deep in the
  candidate (typically index 12) and in prompt data (user uploads). The
  candidate text contains `http://googleusercontent.com/image_generation_content/{n}`
  placeholders; index *n* is replaced with `![name](lh3-url)`. Unreferenced
  pairs become attachments. `_collect_media_urls` is also the extension point
  for new Gemini media encodings (e.g. `data:image/…`).
- Title fallback: when the page title is missing/implausible (image chats use
  the raw prompt JSON as `<title>`), derive a short title from the first user
  message's first prose line.

## Attachments model

Every message carries `attachments: [{kind, name, url, ref}]` where
`kind ∈ image|audio|video|file` (`_kind_for` by extension/hint), `url` is an
`http(s)://` or `data:` link when the payload has one, and `ref` is the
provider asset id/path otherwise.

`prepare_assets` (file-output mode only):

- `data:` URIs are decoded to `<chat>_assets/NN-<name>` files and linked relatively.
- With `--download-assets`, http(s) attachment URLs **and** inline
  `![…](https://…)` images in message text are downloaded the same way;
  failures keep the remote link and warn on stderr.
- stdout mode never downloads; data URIs stay inline.

## Failure philosophy

- Unknown content types/blocks → placeholder note in the output, never a crash.
- Missing expected structure → `ShareExtractError` with the provider-specific
  reason; CLI prints `error: …` and exits `2`, writing nothing for that URL.
- Multi-URL runs continue past individual failures and exit `2` if any failed.
- Parsers must tolerate `None`/missing keys everywhere — provider payloads are
  trusted for shape only after the checks noted above.

## Grok

**Primary:** `GET https://grok.com/rest/app-chat/share_links/{id}` (id is an
opaque percent-encoded segment; decode once, re-quote for the path) → keyed
JSON `{conversation: {conversationId, title, createTime, ...}, responses: [...]}`.
No cookie needed. 400/404 (or a 200 with empty `responses`) means no such
share. The share page itself is only an app shell.

Per response (`_grok_from_payload`): `sender` (`human`/`assistant`, any casing),
`message` text, `createTime`, `responseId`, `model?`.

- Citations: `message` carries `<grok:render card_id="..." type="render_inline_citation">…</grok:render>`
  markup. `cardAttachmentsJson` holds JSON strings keyed by `id` (`{id, url, ...}`);
  resolved citations become `[[n]](url)` with titles from `webSearchResults`
  (`{url, title}`), deduped by URL like other providers. Unresolvable markup is
  left in place and recorded as an `unmodelled_content_type` finding.
- Steps: `steps[].text` strings are the UI thinking trace. `<xai:tool_usage_card>`
  strings become `tools[]` entries (`xai:tool_name` + CDATA args); other step
  texts join into `thinking`. `toolUsageResults` (when present) fills the last
  tool's result.
- Media/files: `generatedImageUrls`, `imageAttachments`, `imageEditUris` (images)
  and `fileAttachments` (files) attach by URL when carried, else by ref; a
  non-empty declared list that yields no attachment is an `attachment_withheld`
  finding. `partial: true` / `streamErrors` become `message_content_withheld` findings.

## Offline files and browser capture

`--save-html PATH` dumps the primary raw payload per provider (ChatGPT backend
JSON — or the fallback HTML —, Claude snapshot JSON, Gemini batchexecute
response body, Grok share_links JSON). `--from-file PATH` reparses such a file
with no network (`extract_from_file` → `_extract_from_text`); the URL argument
still sets provider/provenance, `retrieved_at` is `null`, and findings start
with `offline_reparse`. A saved Claude page shell or a bare Gemini share page
HTML is **not** sufficient input (no conversation/RPC payload inside) and fails
with guidance saying what to save instead.

`capture` is the same path with the transport replaced: a stdlib HTTP server on
`127.0.0.1` prints a bookmarklet; clicked on a share page, it fetches the same
JSON endpoints above with the browser's own session cookies (Gemini: replays
the `ujx1Bf` RPC from the page's WIZ tokens) and POSTs `{url, kind, text}` to
the listener. One capture, 32 MiB cap, then the server exits. Nothing is
automated in the browser; the user clicks the bookmarklet themselves.

## Extending

- **New provider:** add a `ServiceName` literal, a `detect_share_url` branch,
  an `_extract_<provider>(parsed, client) -> conversation dict`, and a `match`
  arm in `extract_share`. Reuse `_message(..., attachments=[...])`.
- **New content type:** handle it in the provider's block loop; if it carries
  media, normalise into an attachment (`_attachment`) rather than inline HTML.
- **New media encoding:** teach `_collect_media_urls` / the relevant block
  handler to produce `(name, url)` or an attachment; download/rendering then
  comes for free.
- Always add an offline fixture test in `tests/` using synthetic payloads in
  the shapes documented above — no network in tests.
