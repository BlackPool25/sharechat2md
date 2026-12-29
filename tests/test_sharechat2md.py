"""Offline tests: no network. Run: python3 -m unittest discover -s tests -v"""

import base64
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "sharechat2md", Path(__file__).resolve().parent.parent / "sharechat2md.py"
)
assert _spec and _spec.loader
m = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = m
_spec.loader.exec_module(m)


def chatgpt_backend_fixture() -> dict:
    """Backend JSON: branch sibling must be excluded, interpreter code skipped,
    generated chart harvested onto the final assistant message, user image kept."""
    def msg(role, ct, parts=None, extra_mid=None, **kw):
        content = {"content_type": ct, "parts": parts or []}
        content.update(kw)
        return {"message": {"id": kw.get("_id", "x"), "author": {"role": role}, "channel": None,
                            "create_time": 1724717597.0, "metadata": kw.get("_md", {}), "content": content}}

    root = msg("system", "text", [""])
    user = msg("user", "multimodal_text", [
        "Describe this chart",
        {"asset_pointer": "file-service://file-abc", "content_type": "image"},
        {"asset_pointer": "sediment://file-audio1", "content_type": "audio", "name": "voice-note.m4a"},
    ], _md={"attachments": [{"id": "file-doc1", "name": "data.csv", "mimeType": "text/csv"}]})
    code = msg("assistant", "code", [], text='fig.savefig("/mnt/data/chart.png")', _md={"model_slug": "gpt-x"})
    code["message"]["content"]["language"] = "python"
    exec_out = msg("tool", "execution_output", [], text="'/mnt/data/chart.png'")
    final = msg("assistant", "text", ["Here is the chart:\n\n![chart](sandbox:/mnt/data/chart.png)"],
                _md={"model_slug": "gpt-x"})
    # Branch sibling: regenerated answer NOT on current_node path (only in mapping).
    sibling = msg("assistant", "text", ["WRONG BRANCH"])
    mapping = {}
    def node(nid, message, parent=None, children=None):
        mapping[nid] = {"id": nid, "parent": parent, "children": children or [], "message": message}
    node("root", root["message"])
    node("u1", user["message"], parent="root", children=["code1"])
    node("code1", code["message"], parent="u1", children=["exec1"])
    node("exec1", exec_out["message"], parent="code1", children=["final"])
    node("final", final["message"], parent="exec1", children=[])
    node("sib", sibling["message"], parent="u1", children=[])
    return {"title": "Chart Q", "default_model_slug": "gpt-x", "mapping": mapping, "current_node": "final"}


class ChatGptBackendTests(unittest.TestCase):
    def test_mapping_walk_excludes_branch_and_keeps_media(self):
        data = chatgpt_backend_fixture()
        entries = m._chatgpt_linear_from_mapping(data)
        conv_msgs = m._chatgpt_messages_from_linear({**data, "linear_conversation": entries})
        self.assertEqual([x["role"] for x in conv_msgs], ["user", "assistant"])
        self.assertNotIn("WRONG BRANCH", conv_msgs[1]["content"])
        kinds = {(a["kind"], a["name"]) for a in conv_msgs[0]["attachments"]}
        self.assertIn(("image", "file-abc"), kinds)
        self.assertIn(("audio", "voice-note.m4a"), kinds)
        self.assertIn(("file", "data.csv"), kinds)
        gen = {(a["kind"], a["name"]) for a in conv_msgs[1]["attachments"]}
        self.assertIn(("image", "chart.png"), gen)
        self.assertIn("sandbox:/mnt/data/chart.png", conv_msgs[1]["content"])

    def test_detect_short_gemini_links(self):
        self.assertEqual(m.detect_share_url("https://share.gemini.google/abcXYZ").needs_resolve, True)
        gco = m.detect_share_url("https://g.co/gemini/share/deadbeef")
        self.assertEqual((gco.service, gco.share_id), ("gemini", "deadbeef"))
        self.assertIsNone(m.detect_share_url("https://example.com/share/x"))


class ClaudeTests(unittest.TestCase):
    def test_artifact_uploads_and_order(self):
        data_uri = "data:image/png;base64," + base64.b64encode(b"PNGDATA").decode()
        snap = {
            "snapshot_name": "Viz Chat",
            "chat_messages": [
                {"sender": "human", "uuid": "h1", "created_at": "2026-01-01T00:00:00Z",
                 "content": [
                     {"type": "text", "text": "make a chart of this"},
                     {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": base64.b64encode(b"PNGDATA").decode()}},
                 ],
                 "attachments": [{"file_name": "notes.txt", "extracted_content": "uploaded notes text"}],
                 "files": []},
                {"sender": "assistant", "uuid": "a1", "created_at": "2026-01-01T00:01:00Z",
                 "content": [
                     {"type": "text", "text": "Building it now."},
                     {"type": "tool_use", "name": "artifacts", "input": {"title": "Chart", "widget_code": "<html>viz</html>"}},
                     {"type": "tool_use", "name": "bash_tool", "input": {}},
                     {"type": "text", "text": "Done, see artifact above."},
                 ], "attachments": [], "files": []},
            ],
        }
        client = _FakeClaudeClient(snap)
        parsed = m.detect_share_url("https://claude.ai/share/uuid-1")
        conv = m._extract_claude(parsed, client)
        self.assertEqual(conv["title"], "Viz Chat")
        user, asst = conv["messages"]
        self.assertIn("uploaded notes text", user["content"])
        self.assertEqual(user["attachments"][0]["url"], data_uri)
        self.assertIn("### Chart", asst["content"])
        self.assertIn("```html\n<html>viz</html>\n```", asst["content"])
        self.assertIn("Building it now.", asst["content"])  # ordered visible text kept
        self.assertNotIn("bash_tool", asst["content"])


class _FakeClaudeClient(m.HttpClient):
    def __init__(self, payload):
        self._payload = payload
        super().__init__()

    def request(self, url, *, method="GET", data=None, headers=None, accept="*/*", referer=None):
        return json.dumps(self._payload).encode()

    def get_json(self, url, *, referer=None):
        return self._payload


class GeminiTests(unittest.TestCase):
    def test_image_placeholder_substitution(self):
        name, url = "out.png", "https://lh3.googleusercontent.com/gg/XYZ=mp2"
        candidate = [["r1", ["http://googleusercontent.com/image_generation_content/0\n\n"], None, None, None, None, None,
                      [2], "und", None, None, [None, None, None, None, None, None, [3], [[[[None, None, None, [None, 1, name, url]]]]]]]]
        pairs, seen = [], set()
        m._collect_media_urls(candidate, pairs, seen)
        self.assertEqual(pairs, [(name, url)])
        text = "http://googleusercontent.com/image_generation_content/0\n\n"
        for i, (n, u) in enumerate(pairs):
            text = text.replace(f"http://googleusercontent.com/image_generation_content/{i}", f"![{n}]({u})")
        self.assertEqual(text, f"![{name}]({url})\n\n")


class OutputTests(unittest.TestCase):
    def test_slug_and_unique_never_overwrite(self):
        self.assertEqual(m.slugify("Hello, World! Paris Trip"), "hello-world-paris-trip")
        self.assertEqual(m.slugify("!!!", "fallback-id"), "fallback-id")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "chat.md").write_text("old")
            got = m.unique_path(p, "chat", ".md")
            self.assertEqual(got.name, "chat-2.md")

    def test_markdown_roles_and_data_asset_materialisation(self):
        conv = {"service": "claude", "share_id": "x", "source_url": "https://claude.ai/share/x",
                "title": "T", "metadata": {},
                "messages": [
                    {"role": "user", "content": "hi", "timestamp": None, "model": None,
                     "attachments": [{"kind": "image", "name": "pic.png",
                                      "url": "data:image/png;base64," + base64.b64encode(b"PNG").decode(), "ref": ""}]},
                    {"role": "assistant", "content": "hello", "timestamp": "2026-01-01T00:00:00+00:00",
                     "model": "claude-x", "attachments": []},
                ]}
        with tempfile.TemporaryDirectory() as td:
            md_path = Path(td) / "t.md"
            asset_map, warnings = m.prepare_assets(conv, client=m.HttpClient(), md_path=md_path, download=False)
            self.assertEqual(warnings, [])
            self.assertTrue((Path(td) / asset_map[list(asset_map)[0]]).read_bytes() == b"PNG")
            md = m.to_markdown(conv, asset_map=asset_map)
        self.assertIn("## User", md)
        self.assertIn("## Assistant", md)
        self.assertIn("![pic.png](t_assets/01-pic.png)", md)
        self.assertIn("claude-x", md)

    def test_batchexecute_parser_still_works(self):
        payload = [["wrb.fr", "ujx1Bf", json.dumps([[None, [[[], None, [["hello"]], [[["r1", ["world"]]]]]]]]), None]]
        raw = ")]}'\n" + json.dumps(payload)
        self.assertIsInstance(m._parse_batchexecute_response(raw, "ujx1Bf"), list)


class RobustnessTests(unittest.TestCase):
    def test_malformed_chatgpt_payloads_do_not_crash(self):
        self.assertEqual(m._chatgpt_messages_from_linear({"linear_conversation": ["badnode", {"message": "str"}]}), [])
        self.assertEqual(m._chatgpt_linear_from_mapping({"mapping": {"a": "str"}, "current_node": ["x"]}), [])
        self.assertEqual(m._chatgpt_linear_from_mapping({"mapping": ["notdict"], "current_node": "a"}), [])

    def test_iso_time_overflow_and_bool(self):
        self.assertIsNone(m._iso_time(1e20))
        self.assertIsNone(m._iso_time(float("inf")))
        self.assertIsNone(m._iso_time(True))

    def test_parts_string_and_text_plus_pointer(self):
        text, atts = m._chatgpt_parts_to_md("plain string content")
        self.assertEqual(text, "plain string content")
        text, atts = m._chatgpt_parts_to_md([{"text": "caption", "asset_pointer": "file-service://f1", "content_type": "image"}])
        self.assertIn("caption", text)
        self.assertEqual([(a["kind"], a["ref"]) for a in atts], [("image", "file-service://f1")])

    def test_safe_urls_string_not_char_iterated(self):
        out = m._replace_chatgpt_references("see X here", [{"matched_text": "X", "name": "lbl", "safe_urls": "https://example.com"}])
        self.assertNotIn("](h)", out)
        self.assertIn("lbl", out)

    def test_pending_generated_files_flushed_at_tail(self):
        data = {"linear_conversation": [
            {"message": {"author": {"role": "user"}, "content": {"content_type": "text", "parts": ["q"]}, "metadata": {}}},
            {"message": {"author": {"role": "assistant"}, "channel": None, "content": {"content_type": "code", "language": "python", "text": "savefig('/mnt/data/tail.png')"}, "metadata": {}}},
        ]}
        msgs = m._chatgpt_messages_from_linear(data)
        self.assertEqual(msgs[-1]["attachments"][0]["name"], "tail.png")

    def test_claude_string_content_and_file_id_only_attachment(self):
        snap = {"snapshot_name": "S", "chat_messages": [
            {"sender": "human", "uuid": "h", "content": "plain question", "attachments": [{"file_id": "file-9"}], "files": []}]}
        conv = m._extract_claude(m.detect_share_url("https://claude.ai/share/u1"), _FakeClaudeClient(snap))
        self.assertEqual(conv["messages"][0]["content"], "plain question")
        self.assertEqual(conv["messages"][0]["attachments"][0]["ref"], "file-9")

    def test_gemini_short_turn_kept_and_batch_guard(self):
        payload = [["wrb.fr", "ujx1Bf", 42, None], ["wrb.fr", "ujx1Bf", json.dumps([[None, []]]), None]]
        raw = ")]}'\n" + json.dumps(payload)
        self.assertEqual(m._parse_batchexecute_response(raw, "ujx1Bf"), [[None, []]])

    def test_slug_reserved_and_fallback_sanitized(self):
        self.assertNotEqual(m.slugify("CON"), "con")
        self.assertEqual(m.slugify("", "../../evil"), "evil")

    def test_unique_path_broken_symlink_taken(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "chat.md").symlink_to(p / "missing-target.md")
            self.assertEqual(m.unique_path(p, "chat", ".md").name, "chat-2.md")

    def test_safe_asset_name_truncates_bytes(self):
        name = m._safe_asset_name(1, "畫" * 100 + ".png", "file")
        self.assertLessEqual(len(name.encode("utf-8")), 200)
        self.assertTrue(name.endswith(".png"))

    def test_atomic_write_exclusive_refuses_symlink_and_sanitizes(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            victim = p / "victim.txt"
            victim.write_text("keep")
            link = p / "out.md"
            link.symlink_to(victim)
            with self.assertRaises(m.ShareExtractError):
                m._atomic_write(link, "evil", exclusive=True)
            self.assertEqual(victim.read_text(), "keep")
            target = p / "ok.md"
            m._atomic_write(target, "bad \ud800 char")
            self.assertIn("�", target.read_text(encoding="utf-8"))

    def test_fence_longest_run(self):
        fenced = m._fence("a ```` b", "text")
        self.assertTrue(fenced.startswith("`````text"))

    def test_data_uri_mime_ext_wins_and_non_base64_skipped(self):
        conv = {"messages": [{"attachments": [
            {"kind": "image", "name": "evil.exe", "url": "data:image/png;base64," + base64.b64encode(b"PNG").decode(), "ref": ""},
            {"kind": "image", "name": "raw.png", "url": "data:image/png,%89PNG", "ref": ""},
        ]}]}
        with tempfile.TemporaryDirectory() as td:
            mapping, warnings = m.prepare_assets(conv, client=m.HttpClient(), md_path=Path(td) / "c.md", download=False)
            self.assertEqual(len(mapping), 1)
            self.assertTrue(list(mapping.values())[0].endswith(".png"))
            self.assertEqual(len(warnings), 1)

    def test_detect_port_and_scheme_relative(self):
        parsed = m.detect_share_url("https://chatgpt.com:443/share/abc")
        self.assertIsNotNone(parsed)
        parsed2 = m.detect_share_url("//claude.ai/share/abc")
        self.assertIsNotNone(parsed2)
        self.assertTrue(parsed2.url.startswith("https://"))


class _FakeResponse:
    def __init__(self, body: bytes = b"{}", url: str = "https://x/"):
        self._body, self._url, self._pos = body, url, 0

    def read(self, n: int = -1) -> bytes:
        if self._pos >= len(self._body):
            return b""
        chunk = self._body[self._pos:self._pos + (n if n > 0 else len(self._body))]
        self._pos += len(chunk)
        return chunk

    def geturl(self) -> str:
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _ScriptedOpener:
    """open() replays a script: HTTPError instances to raise, then a response."""

    def __init__(self, script):
        self.script, self.calls = list(script), 0

    def open(self, req, timeout=None):
        self.calls += 1
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _http_error(code: int, retry_after: str | None = None):
    import urllib.error
    headers = {"Retry-After": retry_after} if retry_after else {}
    return urllib.error.HTTPError("https://x/", code, "err", headers, None)


class EfficiencyTests(unittest.TestCase):
    def test_retry_on_503_then_success_honors_retry_after(self):
        from unittest.mock import patch
        client = m.HttpClient()
        client.opener = _ScriptedOpener([_http_error(503, "0"), _FakeResponse(b"ok")])
        with patch.object(m.time, "sleep", lambda s: None) as slp:
            body = client.request("https://example.com/x")
        self.assertEqual(body, b"ok")
        self.assertEqual(client.opener.calls, 2)

    def test_no_retry_on_403_status_attached(self):
        from unittest.mock import patch
        client = m.HttpClient()
        client.opener = _ScriptedOpener([_http_error(403)])
        with patch.object(m.time, "sleep", lambda s: None):
            with self.assertRaises(m.ShareExtractError) as ctx:
                client.request("https://example.com/x")
        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(client.opener.calls, 1)

    def test_chatgpt_status_403_skips_html_fallback(self):
        class C(m.HttpClient):
            def __init__(self):
                super().__init__()
                self.html_calls = 0

            def request(self, url, *, method="GET", data=None, headers=None, accept="*/*", referer=None):
                raise m.ShareExtractError("HTTP 403", status=403)

            def get_text(self, url, *, referer=None):
                self.html_calls += 1
                return "<html></html>"

        client = C()
        parsed = m.detect_share_url("https://chatgpt.com/share/abc")
        with self.assertRaises(m.ShareExtractError):
            m._extract_chatgpt(parsed, client)
        self.assertEqual(client.html_calls, 0)

    def test_parallel_asset_downloads_all_mapped_in_order(self):
        import threading
        conv = {"messages": [{"attachments": [
            {"kind": "image", "name": f"p{i}.png", "url": f"https://img.example/p{i}.png", "ref": ""} for i in range(6)
        ]}]}
        calls: list[str] = []
        lock = threading.Lock()

        class C(m.HttpClient):
            def download(self, url, dest):
                with lock:
                    calls.append(url)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(b"x")
                return None

        with tempfile.TemporaryDirectory() as td:
            mapping, warnings = m.prepare_assets(conv, client=C(), md_path=Path(td) / "c.md", download=True)
        self.assertEqual(warnings, [])
        self.assertEqual(len(mapping), 6)
        self.assertEqual(len(calls), 6)
        self.assertTrue(list(mapping.values())[0].endswith("01-p0.png"))

    def test_main_exit_code_1_on_bad_url(self):
        self.assertEqual(m.main(["not-a-share-url"]), 1)


class ArchiveSchemaTests(unittest.TestCase):
    def _conv(self):
        snap = {"snapshot_name": "S", "chat_messages": [
            {"sender": "human", "uuid": "h", "content": [{"type": "text", "text": "hi"}], "attachments": [], "files": []},
            {"sender": "assistant", "uuid": "a", "content": [{"type": "text", "text": "yo"}], "attachments": [], "files": []}]}
        return m._extract_claude(m.detect_share_url("https://claude.ai/share/u1"), _FakeClaudeClient(snap))

    def test_schema_fields_present(self):
        conv = self._conv()
        self.assertEqual(conv["schema_version"], 1)
        self.assertIn("retrieved_at", conv)
        self.assertIsInstance(conv["findings"], list)

    def test_withheld_asset_finding(self):
        data = chatgpt_backend_fixture()
        entries = m._chatgpt_linear_from_mapping(data)
        msgs = m._chatgpt_messages_from_linear({**data, "linear_conversation": entries})
        conv = m._conversation("chatgpt", m.detect_share_url("https://chatgpt.com/share/x"), "T", msgs)
        codes = {f["code"] for f in conv["findings"]}
        self.assertIn("asset_without_url", codes)

    def test_verify_ok_and_failures(self):
        conv = self._conv()
        self.assertEqual(m.verify_conversation(conv), [])
        bad = dict(conv, schema_version=99)
        self.assertTrue(any("schema_version" in p for p in m.verify_conversation(bad)))
        bad2 = dict(conv, messages=[])
        self.assertTrue(m.verify_conversation(bad2))
        bad3 = json.loads(json.dumps(conv))
        bad3["messages"][0]["role"] = "robot"
        self.assertTrue(m.verify_conversation(bad3))

    def test_verify_cli(self):
        conv = self._conv()
        with tempfile.TemporaryDirectory() as td:
            good = Path(td) / "good.json"
            good.write_text(json.dumps(conv), encoding="utf-8")
            bad = Path(td) / "bad.json"
            bad.write_text('{"schema_version": 42}', encoding="utf-8")
            self.assertEqual(m.main(["verify", str(good)]), 0)
            self.assertEqual(m.main(["verify", str(bad)]), 1)
            self.assertEqual(m.main(["verify"]), 2)


class CitationsTests(unittest.TestCase):
    def test_chatgpt_numbered_refs_dedupe_and_sources(self):
        refs = [
            {"matched_text": "alpha", "name": "Alpha Site", "items": [{"url": "https://a.example/1"}]},
            {"matched_text": "beta", "name": "Alpha Again", "items": [{"url": "https://a.example/1"}]},
            {"matched_text": "gamma", "name": "Gamma", "safe_urls": ["https://g.example/9"]},
        ]
        text, sources = m._apply_chatgpt_references("alpha then beta then gamma", refs)
        self.assertIn("[[1]](https://a.example/1)", text)
        self.assertIn("[[2]](https://g.example/9)", text)
        self.assertEqual([(s["n"], s["url"]) for s in sources], [(1, "https://a.example/1"), (2, "https://g.example/9")])
        self.assertIn("1. [Alpha Site](https://a.example/1)", m._sources_markdown(sources))

    def test_chatgpt_ref_label_cleaned(self):
        refs = [{"matched_text": "alpha", "name": "([Some Title](https://t.example/x))", "items": [{"url": "https://t.example/x"}]}]
        _, sources = m._apply_chatgpt_references("alpha", refs)
        self.assertEqual(sources[0]["label"], "Some Title")

    def test_claude_web_search_sources(self):
        snap = {"snapshot_name": "S", "chat_messages": [
            {"sender": "human", "uuid": "h", "content": [{"type": "text", "text": "q"}], "attachments": [], "files": []},
            {"sender": "assistant", "uuid": "a", "content": [
                {"type": "tool_result", "name": "web_search", "content": [
                    {"type": "knowledge", "title": "Example Result", "url": "https://ex.example/r", "text": "excerpt text here"}]},
                {"type": "text", "text": "answer", "citations": [{"url": "https://ex.example/r", "title": "Dup"}]},
            ], "attachments": [], "files": []}]}
        conv = m._extract_claude(m.detect_share_url("https://claude.ai/share/u1"), _FakeClaudeClient(snap))
        asst = conv["messages"][1]
        self.assertEqual(len(asst["sources"]), 1)  # deduped across tool_result + block citations
        self.assertIn("**Sources:**", asst["content"])
        self.assertIn("https://ex.example/r", asst["content"])

    def test_gemini_sources_from_candidate(self):
        candidate = ["r1", ["the answer"], None, None, ["A Great Source", "https://great.example/article"], 0]
        sources = m._gemini_sources_from_answer([[candidate]])
        self.assertEqual([(s["label"], s["url"]) for s in sources], [("A Great Source", "https://great.example/article")])


class ThinkingToolsTests(unittest.TestCase):
    def test_chatgpt_thoughts_and_code_tools_preserved(self):
        def node(role, ct, **kw):
            content = {"content_type": ct}
            content.update(kw.pop("content", {}))
            return {"message": {"author": {"role": role}, "channel": kw.get("channel"), "metadata": kw.get("metadata", {}), "content": content}}
        data = {"linear_conversation": [
            node("user", "text", content={"parts": ["q"]}),
            node("assistant", "thoughts", content={"thoughts": [{"summary": "plan", "content": "deep plan"}]}),
            node("assistant", "code", content={"language": "python", "text": "plot()"}),
            node("tool", "execution_output", content={"text": "saved chart"}),
            node("assistant", "text", content={"parts": ["done"]}),
        ]}
        msgs = m._chatgpt_messages_from_linear(data)
        asst = msgs[-1]
        self.assertIn("deep plan", asst["thinking"])
        self.assertTrue(asst["tools"][0]["name"].startswith("code"))
        self.assertEqual(asst["tools"][0]["result"], "saved chart")
        md_default = m.to_markdown({"service": "chatgpt", "share_id": "x", "source_url": "u", "title": "T", "messages": msgs})
        self.assertNotIn("deep plan", md_default)
        md_full = m.to_markdown({"service": "chatgpt", "share_id": "x", "source_url": "u", "title": "T", "messages": msgs}, include_thinking=True, include_tools=True)
        self.assertIn("<summary>Thinking</summary>", md_full)
        self.assertIn("**Tool `code:python`**", md_full)

    def test_claude_thinking_block_and_tool_pairing(self):
        snap = {"snapshot_name": "S", "chat_messages": [
            {"sender": "human", "uuid": "h", "content": [{"type": "text", "text": "q"}], "attachments": [], "files": []},
            {"sender": "assistant", "uuid": "a", "content": [
                {"type": "thinking", "thinking": "secret reasoning"},
                {"type": "tool_use", "id": "t1", "name": "bash_tool", "input": {"command": "ls"}},
                {"type": "tool_result", "tool_use_id": "t1", "name": "bash_tool", "content": [{"type": "text", "text": "file.txt"}]},
                {"type": "text", "text": "answer"},
            ], "attachments": [], "files": []}]}
        conv = m._extract_claude(m.detect_share_url("https://claude.ai/share/u1"), _FakeClaudeClient(snap))
        asst = conv["messages"][1]
        self.assertEqual(asst["thinking"], "secret reasoning")
        self.assertEqual(asst["tools"], [{"name": "bash_tool", "input": '{"command": "ls"}', "result": "file.txt"}])
        self.assertNotIn("secret reasoning", asst["content"])


class OfflineFileTests(unittest.TestCase):
    def test_chatgpt_backend_json_file(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "saved.json"
            p.write_text(json.dumps(chatgpt_backend_fixture()), encoding="utf-8")
            conv = m.extract_from_file("https://chatgpt.com/share/feacac46-4201-48c5-9fb6-e3109475c8c8", p)
        self.assertEqual(conv["title"], "Chart Q")
        self.assertIsNone(conv["retrieved_at"])
        self.assertEqual(conv["findings"][0]["code"], "offline_reparse")
        self.assertEqual(conv["metadata"]["via"], "file")

    def test_chatgpt_turbo_html_file(self):
        entries = [
            {"message": {"author": {"role": "user"}, "channel": None, "create_time": 1.0, "metadata": {}, "content": {"content_type": "text", "parts": ["hello from html"]}}},
            {"message": {"author": {"role": "assistant"}, "channel": "final", "create_time": 2.0, "metadata": {}, "content": {"content_type": "text", "parts": ["hi there"]}}},
        ]
        table = [{"loaderData": 1}, {"routes/share.x": 2}, {"serverResponse": 3}, {"data": 4}, {"title": 5, "linear_conversation": entries}, "HTML Title"]
        chunk = json.dumps(table)
        html = f"<html><head><title>ignored</title></head><body><script>self.__data=streamController.enqueue({json.dumps(chunk)})</script></body></html>"
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "page.html"
            p.write_text(html, encoding="utf-8")
            conv = m.extract_from_file("https://chatgpt.com/share/abc", p)
        self.assertEqual(conv["title"], "HTML Title")
        self.assertEqual(conv["messages"][0]["content"], "hello from html")

    def test_claude_snapshot_json_file_and_html_rejected(self):
        snap = {"snapshot_name": "S", "chat_messages": [
            {"sender": "human", "uuid": "h", "content": [{"type": "text", "text": "q"}], "attachments": [], "files": []}]}
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "snap.json"
            p.write_text(json.dumps(snap), encoding="utf-8")
            conv = m.extract_from_file("https://claude.ai/share/u1", p)
            self.assertEqual(conv["messages"][0]["content"], "q")
            bad = Path(td) / "page.html"
            bad.write_text("<html>app shell</html>", encoding="utf-8")
            with self.assertRaises(m.ShareExtractError):
                m.extract_from_file("https://claude.ai/share/u1", bad)

    def test_gemini_batchexecute_file(self):
        inner = [[None, [[["c1", "r1"], None, [["user q"]], [[["rc1", ["answer text"]]]], [1700000000, 0]]], [None, "Gem Title"]]]
        row = ["wrb.fr", "ujx1Bf", json.dumps(inner), None]
        raw = ")]}'\n" + json.dumps([row])
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "resp.txt"
            p.write_text(raw, encoding="utf-8")
            conv = m.extract_from_file("https://gemini.google.com/share/36f093432fc9", p)
        self.assertEqual(conv["title"], "Gem Title")
        self.assertEqual([x["content"] for x in conv["messages"]], ["user q", "answer text"])

    def test_save_raw_writes_claude_snapshot(self):
        snap = {"snapshot_name": "S", "chat_messages": [
            {"sender": "human", "uuid": "h", "content": [{"type": "text", "text": "q"}], "attachments": [], "files": []}]}

        class C(m.HttpClient):
            def request(self, url, *, method="GET", data=None, headers=None, accept="*/*", referer=None):
                return json.dumps(snap).encode()

        with tempfile.TemporaryDirectory() as td:
            raw_path = Path(td) / "raw.json"
            conv = m.extract_share("https://claude.ai/share/u1", client=C(), save_raw=raw_path)
            self.assertEqual(json.loads(raw_path.read_text(encoding="utf-8"))["snapshot_name"], "S")
            self.assertEqual(conv["messages"][0]["content"], "q")


class GrokTests(unittest.TestCase):
    def _payload(self):
        card = json.dumps({"id": "c1", "url": "https://ex.example/src"})
        return {
            "conversation": {"conversationId": "conv-1", "title": "Grok Chat"},
            "responses": [
                {"responseId": "r1", "sender": "human", "createTime": "2026-01-01T00:00:00Z", "message": "question?"},
                {"responseId": "r2", "sender": "ASSISTANT", "createTime": "2026-01-01T00:01:00Z", "model": "grok-x",
                 "message": 'answer <grok:render card_id="c1" type="render_inline_citation">x</grok:render> end',
                 "cardAttachmentsJson": [card],
                 "webSearchResults": [{"url": "https://ex.example/src", "title": "Example Source"}],
                 "generatedImageUrls": ["https://img.example/chart.png"],
                 "fileAttachments": [{"fileId": "f1", "name": "data.csv"}],
                 "partial": True,
                 "steps": [
                     {"text": ["Searching the web"], "tags": ["header"]},
                     {"text": ['<xai:tool_usage_card><xai:tool_name>web_search</xai:tool_name><xai:tool_args><![CDATA[{"query":"q"}]]></xai:tool_args></xai:tool_usage_card>']},
                 ]},
            ],
        }

    def test_detect_and_parse(self):
        parsed = m.detect_share_url("https://grok.com/share/bGVnYWN5_abc-123")
        self.assertEqual((parsed.service, parsed.share_id), ("grok", "bGVnYWN5_abc-123"))
        conv = m._grok_from_payload(self._payload(), parsed)
        self.assertEqual(conv["title"], "Grok Chat")
        user, asst = conv["messages"]
        self.assertEqual((user["role"], asst["role"]), ("user", "assistant"))
        self.assertIn("[[1]](https://ex.example/src)", asst["content"])
        self.assertEqual(asst["sources"], [{"n": 1, "label": "Example Source", "url": "https://ex.example/src"}])
        self.assertIn("Searching the web", asst["thinking"])
        self.assertEqual(asst["tools"][0]["name"], "web_search")
        kinds = {(a["kind"], a["name"]) for a in asst["attachments"]}
        self.assertIn(("image", "chart.png"), kinds)
        self.assertIn(("file", "data.csv"), kinds)
        self.assertTrue(any(f["code"] == "message_content_withheld" for f in conv["findings"]))

    def test_empty_responses_rejected(self):
        parsed = m.detect_share_url("https://grok.com/share/x_1")
        with self.assertRaises(m.ShareExtractError):
            m._grok_from_payload({"conversation": {"title": "t"}, "responses": []}, parsed)

    def test_from_file_and_verify(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "grok.json"
            p.write_text(json.dumps(self._payload()), encoding="utf-8")
            conv = m.extract_from_file("https://grok.com/share/bGVnYWN5_abc-123", p)
        self.assertEqual(conv["service"], "grok")
        self.assertEqual(m.verify_conversation(conv), [])


def _sample_conv():
    return {
        "schema_version": 1, "service": "claude", "share_id": "u1", "source_url": "https://claude.ai/share/u1",
        "title": "Orig Title", "retrieved_at": None, "metadata": {}, "findings": [],
        "messages": [
            {"role": "user", "content": "q", "timestamp": None, "id": "h", "model": None, "attachments": [], "sources": [], "thinking": "", "tools": []},
            {"role": "assistant", "content": "here:\n\n### app.py\n\n```python\nprint('x')\n```\n\n```text\nplain note\n```", "timestamp": None, "id": "a", "model": None, "attachments": [], "sources": [], "thinking": "", "tools": []},
        ],
    }


class ExtrasATests(unittest.TestCase):
    def test_frontmatter(self):
        md = m.to_markdown(_sample_conv(), frontmatter=True)
        self.assertTrue(md.startswith("---\n"))
        self.assertIn('service: claude', md)
        self.assertIn('title: "Orig Title"', md)

    def test_extract_code_blocks_named_and_snippets(self):
        conv = _sample_conv()
        conv["messages"][1]["tools"] = [
            {"name": "code", "input": "plot(x)", "result": ""},
            {"name": "bash_tool", "input": '{"command": "ls -la"}', "result": ""},
        ]
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "code"
            n = m.extract_code_blocks(conv, target)
            names = sorted(p.name for p in target.iterdir())
        self.assertEqual(n, 4)
        self.assertTrue(any(name.endswith(".sh") for name in names), names)
        self.assertTrue(any(name.endswith("app.py") for name in names), names)
        self.assertTrue(any(name.endswith("txt") for name in names), names)

    def test_write_one_title_override_and_output_dir(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td:
            outdir = Path(td) / "out"
            with patch.object(m, "extract_share", lambda url, client=None, save_raw=None: _sample_conv()):
                written = m._write_one("https://claude.ai/share/u1", output=None, fmt="markdown", pretty=False, download_assets=False, client=m.HttpClient(), output_dir=str(outdir), title_override="My Title", frontmatter=True)
            self.assertEqual(written.parent, outdir)
            self.assertEqual(written.name, "my-title.md")
            self.assertIn("# My Title", written.read_text(encoding="utf-8"))

    def test_inspect_and_quiet_main(self):
        import contextlib, io, os
        from unittest.mock import patch
        with patch.object(m, "extract_share", lambda url, client=None, save_raw=None: _sample_conv()):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(m.main(["inspect", "https://claude.ai/share/u1"]), 0)
            self.assertIn("2 messages (1 user, 1 assistant)", buf.getvalue())
            with tempfile.TemporaryDirectory() as td:
                old = os.getcwd()
                os.chdir(td)
                try:
                    err = io.StringIO()
                    with contextlib.redirect_stderr(err):
                        rc = m.main(["-q", "https://claude.ai/share/u1"])
                    self.assertEqual(rc, 0)
                    self.assertEqual(err.getvalue(), "")
                    self.assertTrue((Path(td) / "orig-title.md").exists())
                finally:
                    os.chdir(old)


class ExtrasBTests(unittest.TestCase):
    def test_embed_assets_data_uri(self):
        conv = {"messages": [{"attachments": [{"kind": "image", "name": "p.png", "url": "https://img.example/p.png", "ref": ""}]}]}

        class C(m.HttpClient):
            def download_bytes(self, url, cap=32 * 1024 * 1024):
                return b"\x89PNGDATA", None

        mapping, warnings = m.prepare_assets(conv, client=C(), md_path=None, download=False, embed=True)
        self.assertEqual(warnings, [])
        self.assertTrue(mapping["https://img.example/p.png"].startswith("data:image/png;base64,"))

    def test_redact_obj(self):
        conv = {"messages": [{"content": "key AKIA1234567890ABCDEF and password=hunter2secret\n-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----"}]}
        n = m._redact_obj(conv)
        self.assertGreaterEqual(n, 3)
        text = conv["messages"][0]["content"]
        self.assertNotIn("AKIA1234567890ABCDEF", text)
        self.assertNotIn("hunter2secret", text)
        self.assertNotIn("BEGIN RSA", text)
        self.assertIn("REDACTED", text)

    def test_stdin_urls(self):
        import contextlib, io, os
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td:
            old_cwd, old_stdin = os.getcwd(), m.sys.stdin
            os.chdir(td)
            m.sys.stdin = io.StringIO("https://claude.ai/share/u1\n# comment\nhttps://claude.ai/share/u2\n")
            try:
                with patch.object(m, "extract_share", lambda url, client=None, save_raw=None: _sample_conv()):
                    with contextlib.redirect_stderr(io.StringIO()):
                        rc = m.main(["-"])
            finally:
                m.sys.stdin = old_stdin
                os.chdir(old_cwd)
            self.assertEqual(rc, 0)
            self.assertEqual(sorted(p.name for p in Path(td).glob("*.md")), ["orig-title-2.md", "orig-title.md"])

    def test_html_twin_missing_and_fake_pandoc(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "chat.md"
            with patch.object(m, "extract_share", lambda url, client=None, save_raw=None: _sample_conv()):
                with patch.object(m.shutil, "which", lambda name: None):
                    m._write_one("https://claude.ai/share/u1", output=str(out), fmt="markdown", pretty=False, download_assets=False, client=m.HttpClient(), html_twin=True)
            self.assertTrue(out.exists())
            self.assertFalse(out.with_suffix(".html").exists())

            def fake_run(cmd, capture_output=True, text=True, timeout=0):
                Path(cmd[-1]).write_text("<html></html>", encoding="utf-8")

                class P:
                    returncode = 0
                    stderr = ""
                return P()

            with patch.object(m, "extract_share", lambda url, client=None, save_raw=None: _sample_conv()):
                with patch.object(m.shutil, "which", lambda name: "/usr/bin/pandoc"):
                    with patch.object(m.subprocess, "run", fake_run):
                        m._write_one("https://claude.ai/share/u1", output=str(out), fmt="markdown", pretty=False, download_assets=False, client=m.HttpClient(), html_twin=True)
            self.assertTrue(out.with_suffix(".html").exists())


class CaptureTests(unittest.TestCase):
    def test_bookmarklet_targets_all_providers(self):
        js = m._bookmarklet_js(54321)
        self.assertIn("54321", js)
        for needle in ("/api/chat_snapshots/", "/backend-api/share/", "/rest/app-chat/share_links/", "ujx1Bf", "127.0.0.1"):
            self.assertIn(needle, js)

    def test_capture_server_roundtrip(self):
        import threading, urllib.request
        server = m._make_capture_server(0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            payload = json.dumps({"url": "https://chatgpt.com/share/abc", "kind": "chatgpt-json", "text": "{}"})
            req = urllib.request.Request(f"http://127.0.0.1:{port}/", data=payload.encode(), headers={"Content-Type": "text/plain"}, method="POST")
            with urllib.request.urlopen(req, timeout=10) as resp:
                self.assertEqual(resp.status, 200)
            self.assertEqual(server.captured["url"], "https://chatgpt.com/share/abc")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_extract_from_text_capture_label(self):
        parsed = m.detect_share_url("https://chatgpt.com/share/abc")
        conv = m._extract_from_text(parsed, json.dumps(chatgpt_backend_fixture()), "browser capture")
        self.assertEqual(conv["title"], "Chart Q")
        self.assertIn("browser capture", conv["findings"][0]["message"])


class PackagingTests(unittest.TestCase):
    def test_version_flag(self):
        import contextlib, io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            with self.assertRaises(SystemExit) as ctx:
                m.main(["--version"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn(m.__version__, buf.getvalue())


class VisualMarkupTests(unittest.TestCase):
    def test_box_text_badge_icon_unwrapped(self):
        html = ('<box border radius="2xl"><title size="lg">Section A</title>'
                '<box><text color="secondary">Hello</text><icon name="arrow-down" color="secondary"/>'
                '<badge color="info">CPU</badge></box></box>')
        out = m._chatgpt_visual_markup_to_md(html)
        self.assertIn("**Section A**", out)
        self.assertIn("Hello", out)
        self.assertIn("↓", out)
        self.assertIn("`[CPU]`", out)
        self.assertNotIn("<box", out)

    def test_chart_json_becomes_table(self):
        chart = {"chartType": "pie", "meta": {"title": "Split", "description": "desc"}, "nameKey": "stage", "valueKey": "flops", "data": [{"stage": "Fwd", "flops": 2}]}
        html = "before <Chart content={{" + json.dumps(chart) + "}}/> after"
        out = m._chatgpt_visual_markup_to_md(html)
        self.assertIn("**Chart: Split**", out)
        self.assertIn("| Fwd | 2 |", out)
        self.assertNotIn("<Chart", out)

    def test_image_link_entity_cite(self):
        html = ('<AsyncImage query="a cat diagram" width="100%"/> mid '
                '<Link ref="t1" title="Some Source"/> <Entity value="Titans" category="x"/> <Cite refs={["a"]}/> end')
        out = m._chatgpt_visual_markup_to_md(html)
        self.assertIn("no public URL in share payload", out)
        self.assertIn("a cat diagram", out)
        self.assertIn("Some Source", out)
        self.assertIn("Titans", out)
        self.assertNotIn("<Cite", out)
        self.assertNotIn("<Link", out)

    def test_table_cells_rows(self):
        html = "<table><table-row><table-cell>Token</table-cell><table-cell>1</table-cell></table-row></table>"
        out = m._chatgpt_visual_markup_to_md(html)
        self.assertIn("Token", out)
        self.assertIn("|", out)
        self.assertNotIn("<table", out)


if __name__ == "__main__":
    unittest.main()
