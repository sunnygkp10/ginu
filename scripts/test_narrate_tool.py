"""narrate_tool never returns a tool id, a pattern or a command.

Run:  python scripts/test_narrate_tool.py
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vori.session import narrate_tool  # noqa: E402


class NarrateToolTest(unittest.TestCase):
    def test_unknown_mcp_tool_is_using_server_never_the_id(self):
        out = narrate_tool("mcp__a__b", {})
        self.assertEqual(out, "Using a")
        self.assertNotIn("mcp__", out)

    def test_mcp_server_made_readable(self):
        self.assertEqual(narrate_tool("mcp__claude_ai_Claude_Docs__batch", {}),
                         "Using Claude Docs")
        self.assertEqual(
            narrate_tool("mcp__playwright__browser_take_screenshot", {}),
            "Using the browser")

    def test_vori_tools(self):
        self.assertEqual(narrate_tool("mcp__vori__task_spawn", {}), "Starting a task")
        self.assertEqual(narrate_tool("mcp__vori__memory_search", {}), "Checking memory")

    def test_unknown_plain_tool_is_working(self):
        self.assertEqual(narrate_tool("Mystery", {}), "Working")
        self.assertEqual(narrate_tool("TodoWrite", {}), "Planning")

    def test_no_raw_pattern_or_command(self):
        out = narrate_tool("Grep", {"pattern": r"def _on_tool_use\(self, name"})
        self.assertEqual(out, "Searching the code")
        self.assertNotIn("_on_tool_use", out)

    def test_kept_phrases(self):
        self.assertEqual(narrate_tool("Read", {"file_path": "/x/session.py"}),
                         "Reading session.py")
        self.assertEqual(narrate_tool("Bash", {"command": "cat /secret"}),
                         "Running a command")


if __name__ == "__main__":
    unittest.main()
