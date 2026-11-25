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


class MirrorTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.sdk = Path(directory.name) / "sdk"
        self.wiki = Path(directory.name) / "wiki"
        self.wiki.mkdir()
        self.page = self.wiki / "Review-Rules.md"

    def write_example(self, language: str, target: str, code: str) -> None:
        self.page.write_text(
            f"<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/{target} -->\n"
            f"\n\x60\x60\x60{language}\n{code}\n\x60\x60\x60\n",
            encoding="utf-8",
        )

    def test_examples_and_mutations(self) -> None:
        fixtures = [
            (
                "go",
                "bindings/go/examples_wiki_test.go",
                (
                    'package main\nimport (\n "go.openpit.dev/openpit"\n "log"\n)\n'
                    'func main() { log.Print("start"); log.Fatal(openpit.Check("a // b")) }'
                ),
                (
                    'package openpit\nimport (\n "log"\n "testing"\n)\n'
                    'func TestCheck(t *testing.T) { log.Print("start"); t.Fatal(Check("a // b")) }'
                ),
            ),
            (
                "cpp",
                "bindings/cpp/test/wiki/review_rules_test.cpp",
                '#include <cassert>\nint main() { assert(check("a // b")); }',
                '#include <cassert>\nTEST(Wiki, Check) { ASSERT_TRUE(check("a // b")); }',
            ),
            (
                "python",
                "bindings/python/tests/integration/test_examples_wiki.py",
                'import openpit\nopenpit.check("a // b")',
                "import openpit\n\ndef test_check():\n    openpit.check('a // b')",
            ),
            (
                "ts",
                "bindings/js/tests/examples_wiki.test.ts",
                'import { check } from "sdk";\ncheck("a // b");',
                'import { check, run } from "sdk";\nit("check", () => { check("a // b"); });',
            ),
            (
                "rust",
                "crates/openpit/tests/examples_wiki.rs",
                'use sdk::check;\ncheck("a // b");',
                '#[test]\nfn example() { use sdk::check; /* source */ check("a // b"); }',
            ),
        ]
        for language, target, code, test in fixtures:
            with self.subTest(language=language):
                mirror = self.sdk / target
                mirror.parent.mkdir(parents=True)
                mirror.write_text(test, encoding="utf-8")
                self.write_example(language, target, code)
                self.assertEqual(prepare.check_mirrors(self.wiki, self.sdk), 1)
                self.write_example(language, target, code.replace("a // b", "a // c"))
                with self.assertRaisesRegex(ValueError, "Review-Rules.md:3"):
                    prepare.check_mirrors(self.wiki, self.sdk)
                self.write_example(language, target, code)
                mirror.write_text(test.replace("a // b", "a// b"), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "does not match"):
                    prepare.check_mirrors(self.wiki, self.sdk)

    def test_imports_and_order_are_part_of_the_example(self) -> None:
        self.assertFalse(prepare.cpp_matches("#include <missing>\nrun();", "run();"))
        self.assertFalse(prepare.go_matches("first()\nsecond()", "second()\nfirst()"))
        self.assertFalse(
            prepare.python_matches(
                "import sdk\nrun()",
                "def test_first():\n    import sdk\ndef test_second():\n    run()",
            )
        )
        self.assertFalse(
            prepare.matches_example(
                "ts",
                'import { run } from "sdk";\nrun();',
                'import { run } from "other";\nrun();',
            )
        )

    def test_rust_use_stays_in_order_and_in_place(self) -> None:
        code = "use sdk::a; use sdk::b; a(b());"
        for mirror in (
            "#[test] fn example() { use sdk::b; use sdk::a; a(b()); }",
            "use sdk::a; #[test] fn example() { use sdk::b; a(b()); }",
        ):
            with self.subTest(mirror=mirror):
                self.assertFalse(prepare.matches_example("rust", code, mirror))

    def test_rust_main_must_match_whole(self) -> None:
        code = "fn main() { run(); }"
        mirror = f"#[test] fn example() {{ {code} main(); }}"
        self.assertTrue(prepare.matches_example("rust", code, mirror))
        self.assertFalse(
            prepare.matches_example("rust", code, "#[test] fn example() { run(); }")
        )

    def test_rust_lifetimes_and_char_literals(self) -> None:
        literals = r"""'a '_ 'static 'a' '\'' '\n'"""
        self.assertEqual(prepare.rust_ts_tokens("rust", literals), literals.split())
        code = f"check!({literals});"
        mirror = f"#[test] fn example() {{ {code} }}"
        self.assertTrue(prepare.matches_example("rust", code, mirror))
        self.assertFalse(
            prepare.matches_example("rust", code, mirror.replace("'a'", "'b'"))
        )

    def test_rust_raw_strings(self) -> None:
        for literal in ('r"a // b"', 'r#"{"note":"a // b"}"#', 'br###"a "# // b"###'):
            with self.subTest(literal=literal):
                self.assertEqual(prepare.rust_ts_tokens("rust", literal), [literal])
                self.assertFalse(
                    prepare.matches_example(
                        "rust", literal, literal.replace("// b", "// c")
                    )
                )

    def test_rust_nested_block_comment(self) -> None:
        target = "crates/openpit/tests/examples_wiki.rs"
        mirror = self.sdk / target
        mirror.parent.mkdir(parents=True)
        comment = "/* outer /* inner */ run(); */"
        with self.assertRaisesRegex(SyntaxError, "nested Rust block comment"):
            prepare.matches_example("rust", "run();", comment)
        for code, test in (("run();", comment), (comment, "run();")):
            with self.subTest(code=code):
                self.write_example("rust", target, code)
                mirror.write_text(test, encoding="utf-8")
                with self.assertRaisesRegex(
                    ValueError,
                    rf"Review-Rules\.md:3 .*{target} .*nested Rust block comment",
                ):
                    prepare.check_mirrors(self.wiki, self.sdk)

    def test_formatter_trailing_commas(self) -> None:
        for language in ("rust", "ts"):
            for code, mirror in (
                ("f(a, b,)", "f(a, b)"),
                ("S { a, }", "S { a }"),
                ("[a,]", "[a]"),
                ("T<A,>", "T<A>"),
                ("f(a, b < c,)", "f(a, b < c)"),
            ):
                with self.subTest(language=language, code=code):
                    self.assertTrue(prepare.matches_example(language, code, mirror))
                    self.assertTrue(prepare.matches_example(language, mirror, code))

    def test_rust_formatter_trailing_commas(self) -> None:
        for code, mirror in (
            ("f(x,)", "f(x)"),
            ("fn f(a: T,)", "fn f(a: T)"),
            ("Some(x,)", "Some(x)"),
            ("<S as P<A, B>>::name(\n    self,\n)", "<S as P<A, B>>::name(self)"),
            ("foo::<T>(x,)", "foo::<T>(x)"),
            ("factory()(x,)", "factory()(x)"),
            ("handlers[0](x,)", "handlers[0](x)"),
            ("run!(x,)", "run!(x)"),
            ("(a, b,)", "(a, b)"),
            ("(a, f(x < y),)", "(a, f(x < y))"),
        ):
            with self.subTest(code=code):
                self.assertTrue(prepare.matches_example("rust", code, mirror))
                self.assertTrue(prepare.matches_example("rust", mirror, code))

    def test_significant_commas(self) -> None:
        for language, code, mirror in (
            ("ts", "[,]", "[]"),
            ("ts", "[a,,]", "[a]"),
            ("rust", "(x,)", "(x)"),
            ("rust", "(a > b,)", "(a > b)"),
            ("rust", "(f(a, b),)", "(f(a, b))"),
            ("rust", "(Vec<A, B>,)", "(Vec<A, B>)"),
            ("rust", "(Ok::<u8, u8>(1),)", "(Ok::<u8, u8>(1))"),
            ("rust", "(|a, b| a + b,)", "(|a, b| a + b)"),
            ("rust", "return (x,)", "return (x)"),
            ("rust", "let (a,) = t;", "let (a) = t;"),
        ):
            with self.subTest(language=language, code=code):
                self.assertFalse(prepare.matches_example(language, code, mirror))
                self.assertFalse(prepare.matches_example(language, mirror, code))
        self.assertEqual(prepare.rust_ts_tokens("ts", "[a,,]"), list("[a,,]"))

    def test_ts_mirror_paths_on_another_page(self) -> None:
        self.page = self.wiki / "Getting-Started.md"
        for name in ("examples_market_data", "examples.readme", "configure", "dry_run"):
            with self.subTest(name=name):
                target = f"bindings/js/tests/{name}.test.ts"
                mirror = self.sdk / target
                mirror.parent.mkdir(parents=True, exist_ok=True)
                mirror.write_text('it("run", () => { run(); });', encoding="utf-8")
                self.write_example("ts", target, "run();")
                self.assertEqual(prepare.check_mirrors(self.wiki, self.sdk), 1)
        self.write_example("ts", "bindings/js/tests/configure.ts", "run();")
        with self.assertRaisesRegex(
            ValueError, r"Getting-Started\.md:3 \(ts\) expected a Test mirror"
        ):
            prepare.check_mirrors(self.wiki, self.sdk)

    def test_ts_import_only(self) -> None:
        code = 'import { Engine as DenoEngine } from "npm:@openpit/engine";'
        mirror = f'{code}\nimport {{ run }} from "sdk";\nrun();'
        self.assertTrue(prepare.matches_example("ts", code, mirror))
        for block in (
            code.replace("Engine as", "Other as"),
            code.replace("npm:", ""),
            "",
            "// empty",
        ):
            with self.subTest(block=block):
                self.assertFalse(prepare.matches_example("ts", block, mirror))

    def test_ts_imports_outside_comments_and_templates(self) -> None:
        code = 'import { Engine } from "@openpit/engine";'
        comment = f"/*\n{code}\n*/"
        self.assertFalse(prepare.matches_example("ts", comment, code))
        self.assertFalse(prepare.matches_example("ts", code, comment))
        line = 'import { X } from "y";'
        template = f"const text = \x60\n{line}\n\x60;"
        self.assertFalse(prepare.matches_example("ts", line, template))
        self.assertTrue(prepare.matches_example("ts", template, template))
        self.assertFalse(
            prepare.matches_example("ts", template, template.replace(line, ""))
        )

    def test_rust_and_ts_require_a_mirror_inside_the_sdk(self) -> None:
        self.sdk.mkdir()
        for language, target in (
            ("rust", "crates/openpit/tests/examples_wiki.rs"),
            ("ts", "bindings/js/tests/examples_wiki.test.ts"),
        ):
            with self.subTest(language=language):
                self.page.write_text(f"```{language}\nrun();\n```\n", encoding="utf-8")
                with self.assertRaisesRegex(
                    ValueError,
                    rf"Review-Rules\.md:1 \({language}\) expected a Test mirror",
                ):
                    prepare.check_mirrors(self.wiki, self.sdk)
                mirror = self.sdk / target
                mirror.parent.mkdir(parents=True)
                mirror.symlink_to(self.page)
                self.write_example(language, target, "run();")
                with self.assertRaisesRegex(
                    ValueError, rf"Review-Rules\.md:3 \({language}\) missing SDK test"
                ):
                    prepare.check_mirrors(self.wiki, self.sdk)

    def test_missing_or_invalid_mirror_cannot_skip_a_block(self) -> None:
        self.sdk.mkdir()
        self.page.write_text("\x60\x60\x60go\nrun()\n\x60\x60\x60\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Test mirror"):
            prepare.check_mirrors(self.wiki, self.sdk)
        self.write_example("go", "../examples_wiki_test.go", "run()")
        with self.assertRaisesRegex(ValueError, "Test mirror"):
            prepare.check_mirrors(self.wiki, self.sdk)
        self.write_example("go", "bindings/go/examples_wiki_test.go", "run()")
        with self.assertRaisesRegex(ValueError, "missing SDK test"):
            prepare.check_mirrors(self.wiki, self.sdk)
        self.write_example("golang", "bindings/go/examples_wiki_test.go", "run()")
        with self.assertRaisesRegex(ValueError, "no matching example"):
            prepare.check_mirrors(self.wiki, self.sdk)

    def test_empty_or_unclosed_example_fails(self) -> None:
        target = "bindings/go/examples_wiki_test.go"
        (self.sdk / target).parent.mkdir(parents=True)
        (self.sdk / target).write_text("package openpit\n", encoding="utf-8")
        self.write_example("go", target, "// empty")
        with self.assertRaisesRegex(ValueError, "does not match"):
            prepare.check_mirrors(self.wiki, self.sdk)
        text = self.page.read_text(encoding="utf-8")
        self.page.write_text(text.rsplit("\n", 2)[0], encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "closing code fence"):
            prepare.check_mirrors(self.wiki, self.sdk)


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
