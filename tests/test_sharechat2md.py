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


if __name__ == "__main__":
    unittest.main()
