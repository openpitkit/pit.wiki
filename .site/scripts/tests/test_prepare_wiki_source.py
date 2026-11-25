# Copyright The Pit Project Owners. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Please see https://openpit.dev and the OWNERS file for details.

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SITE_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = SITE_ROOT / "scripts" / "prepare_wiki_source.py"
SPEC = importlib.util.spec_from_file_location("prepare_wiki_source", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
prepare = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(prepare)


class DiscoveryTests(unittest.TestCase):
    def test_new_pages_are_indexed_and_exported_with_source_identity(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "wiki"
            source.mkdir()
            (source / "Home.md").write_text(
                "# OpenPit Wiki\n\nCurrent development documentation.\n",
                encoding="utf-8",
            )
            (source / "New-Policy.md").write_text(
                "# New Policy\n\nA new policy contract.\n\n[Home](Home)\n",
                encoding="utf-8",
            )
            (source / ".private").mkdir()
            (source / ".private" / "Hidden.md").write_text(
                "# Hidden\n", encoding="utf-8"
            )
            subprocess.run(["git", "init", "-q", str(source)], check=True)
            subprocess.run(["git", "-C", str(source), "add", "."], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(source),
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "-qm",
                    "Fixture",
                ],
                check=True,
            )
            committed = prepare.source_metadata(source)
            self.assertEqual(committed["source_state"], "committed")
            self.assertRegex(committed["revision"], r"^[0-9a-f]{40}$")

            (source / "Future-Page.md").write_text(
                "# Future Page\n\nAn uncommitted release preparation page.\n",
                encoding="utf-8",
            )
            working = prepare.source_metadata(source)
            self.assertEqual(working["revision"], committed["revision"])
            self.assertEqual(working["source_state"], "working-tree")

            docs = root / "docs"
            docs.mkdir()
            (docs / "llms.txt").write_text(
                "# OpenPit Wiki\n\nStart here.\n", encoding="utf-8"
            )
            (source / "AGENTS.override.md").write_text(
                "# Local workspace instructions\n", encoding="utf-8"
            )
            prepare.copy_wiki_files(source, docs)
            self.assertFalse((docs / "AGENTS.override.md").exists())
            prepare.write_discovery_files(docs, working)
            index = (docs / "llms.txt").read_text(encoding="utf-8")
            for path in ("index.md", "New-Policy.md", "Future-Page.md"):
                self.assertIn(f"https://wiki.openpit.dev/markdown/{path}", index)
            self.assertIn("https://wiki.openpit.dev/New-Policy/", index)
            self.assertIn("working-tree", index)
            self.assertIn(committed["revision"], index)
            self.assertNotIn("Hidden", index)
            self.assertNotIn("AGENTS.override", index)
            self.assertIn(
                "Sitemap: https://wiki.openpit.dev/sitemap.xml",
                (docs / "robots.txt").read_text(),
            )

            site = root / "site"
            config_file = root / "mkdocs.yml"
            config_file.write_text(
                "site_name: OpenPit Wiki\nsite_url: https://wiki.openpit.dev/\n"
                f"docs_dir: {json.dumps(str(docs))}\n"
                f"site_dir: {json.dumps(str(site))}\n"
                "theme:\n  name: material\n"
                f"  custom_dir: {json.dumps(str(SITE_ROOT / 'overrides'))}\n"
                f"hooks:\n  - {json.dumps(str(SCRIPT))}\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "mkdocs",
                    "build",
                    "--strict",
                    "-f",
                    str(config_file),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            for name in ("New-Policy", "Future-Page"):
                exported = site / "markdown" / f"{name}.md"
                self.assertEqual(
                    exported.read_bytes(), (docs / f"{name}.md").read_bytes()
                )
                head = (site / name / "index.html").read_text().split("</head>", 1)[0]
                self.assertIn('rel="describedby"', head)
                self.assertIn(f"https://wiki.openpit.dev/markdown/{name}.md", head)
                self.assertIn(committed["revision"], head)
            self.assertIn(
                "[Home](index.md)", (site / "markdown" / "New-Policy.md").read_text()
            )
            self.assertEqual(len(list((site / "markdown").glob("*.md"))), 3)

    def test_build_requires_prepared_source_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = {"docs_dir": directory, "extra": {}}
            with self.assertRaises(FileNotFoundError):
                prepare.on_config(config)
            (Path(directory) / "wiki-source.json").write_text(
                json.dumps({"revision": "unknown", "source_state": "committed"}),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                prepare.on_config(config)


if __name__ == "__main__":
    unittest.main()
