#!/usr/bin/env python3
"""Python unittest suite verifying `Irobuta_Scenario_Inspector_v5.html` against v5 schema and CLI."""
from __future__ import annotations

from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parent
HTML_PATH = ROOT / "Irobuta_Scenario_Inspector_v5.html"
CLI_DIR = ROOT / "cli"
if str(CLI_DIR) not in sys.path:
    sys.path.insert(0, str(CLI_DIR))

from irobuta_cli.planner import build_plan
from irobuta_cli.v5_tags import SCOPED_TAGS


class InspectorStructureParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.wrap_scopes: list[str] = []
        self.inline_quicks: list[str] = []
        self.inputs: dict[str, dict[str, str]] = {}
        self.scripts: list[str] = []
        self._in_script = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v or "") for k, v in attrs}
        if "id" in attr_map:
            self.ids.add(attr_map["id"])
        if "data-wrap-scope" in attr_map:
            self.wrap_scopes.append(attr_map["data-wrap-scope"])
        if "data-insert-inline" in attr_map:
            self.inline_quicks.append(attr_map["data-insert-inline"])
        if tag == "input" and "id" in attr_map:
            self.inputs[attr_map["id"]] = attr_map
        if tag == "script":
            self._in_script = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self._in_script = False

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self.scripts.append(data)


def _extract_js_object_literal(script: str, const_name: str) -> dict:
    marker = f"const {const_name} = {{"
    start = script.find(marker)
    if start < 0:
        raise AssertionError(f"{const_name} not found in HTML script")
    brace_start = script.find("{", start)
    depth = 0
    in_str = None
    escaped = False
    end = -1
    for i in range(brace_start, len(script)):
        ch = script[i]
        if in_str is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_str:
                in_str = None
            continue
        if ch in ("'", '"'):
            in_str = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    if end < 0:
        raise AssertionError(f"Unclosed object literal for {const_name}")
    raw_obj = script[brace_start:end]
    dm = re.search(r"const DEFAULT_MODEL = '([^']+)'", script)
    if dm:
        raw_obj = re.sub(r"\bDEFAULT_MODEL\b", json.dumps(dm.group(1)), raw_obj)
    # Convert JS object literal (single quotes + unquoted identifier keys) into JSON safely
    raw_obj = re.sub(r"([{\s,])([A-Za-z_][A-Za-z0-9_]*)\s*:", r'\1"\2":', raw_obj)
    raw_obj = re.sub(r"'([^'\\]*(?:\\.[^'\\]*)*)'", lambda m: json.dumps(m.group(1)), raw_obj)
    return json.loads(raw_obj)


class ScenarioInspectorV5Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.html_text = HTML_PATH.read_text(encoding="utf-8")
        cls.parser = InspectorStructureParser()
        cls.parser.feed(cls.html_text)
        cls.script = "\n".join(cls.parser.scripts)

    def test_required_controls_and_v5_defaults(self) -> None:
        expected_ids = {
            "folderBtn", "jsonBtn", "saveBtn", "saveAsBtn", "zipBtn",
            "settingsBtn", "sampleBtn", "mergeBtn", "autoBtn", "undoBtn", "redoBtn",
            "shortLimit", "longLimit", "inlineTagSelect", "customInlineInput",
            "insertInlineBtn", "v5TagToolbar", "settingsDialog", "audioDialog",
        }
        missing = expected_ids - self.parser.ids
        self.assertEqual(missing, set(), f"Missing HTML element IDs: {missing}")
        self.assertEqual(self.parser.inputs["shortLimit"].get("value"), "6")
        self.assertEqual(self.parser.inputs["longLimit"].get("value"), "120")
        self.assertEqual(set(self.parser.wrap_scopes), set(SCOPED_TAGS))
        for tag in ("[pause]", "[soft sigh]", "[soft inhale]", "[soft breathy giggle]"):
            self.assertIn(tag, self.parser.inline_quicks)

    def test_no_legacy_v3_emoji_or_schema_fields_written(self) -> None:
        self.assertNotIn("const EMOTIONS", self.script)
        self.assertNotIn("schema_version: 1", self.script)
        self.assertNotIn("data.schema_version!==1", self.script)
        self.assertIn("const SCHEMA_VERSION = 'IrobutaSchemaV5.0'", self.script)

    def test_js_scoped_tags_match_python_cli_exactly(self) -> None:
        m = re.search(r"const SCOPED_TAGS\s*=\s*\[([^\]]+)\]", self.script)
        self.assertIsNotNone(m)
        js_tags = tuple(re.findall(r"'([^']+)'", m.group(1)))
        self.assertEqual(js_tags, SCOPED_TAGS)

    def test_demo_scenario_and_default_settings_pass_cli_build_plan(self) -> None:
        demo_scenario = _extract_js_object_literal(self.script, "DEMO_SCENARIO")
        default_settings = _extract_js_object_literal(self.script, "DEFAULT_SETTINGS")
        self.assertEqual(default_settings["continuationMode"], "off")
        plan = build_plan(demo_scenario, default_settings)
        self.assertEqual(plan["execution"]["total_unit_count"], 3)
        self.assertEqual(plan["requests"][0]["request"]["style_caption"], "穏やかで一定のテンポを保った丁寧な朗読調。")
        self.assertIsNone(plan["requests"][2]["continuation_from"])
        self.assertEqual(plan["requests"][1]["pause_after_ms"], 800)
        self.assertFalse(any(d["level"] in ("error", "warning") for d in plan["diagnostics"]))


if __name__ == "__main__":
    unittest.main()
