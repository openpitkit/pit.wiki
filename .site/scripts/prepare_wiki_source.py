#!/usr/bin/env python3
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

import argparse
import ast
import json
import os
import re
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

SITE_ROOT = Path(__file__).resolve().parents[1]
WIKI_ROOT = SITE_ROOT.parent
DEFAULT_REPO = "https://github.com/openpitkit/pit.wiki.git"
DEFAULT_REF = "master"
SITE_URL = "https://wiki.openpit.dev/"
SKIPPED_SERVICE_PARTS = {"site", "__pycache__", "AGENTS.override.md"}

MARKDOWN_LINK_RE = re.compile(r"(?<!!)\[([^\]]+)\]\(([^)\s]+)(\s+\"[^\"]*\")?\)")
WIKI_LINK_RE = re.compile(r"\[\[([^\[\]\n]+)\]\]")
CANONICAL_CALLOUT_RE = re.compile(
    r"^> Canonical version: <https://wiki\.openpit\.dev/(?:[^<>\s]*/)?"
    r">\r?\n?",
    re.MULTILINE,
)


def env_path(name: str) -> Path | None:
    value = os.environ.get(name)
    return Path(value) if value else None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Prepare ignored MkDocs source files from the Pit wiki."
    )
    parser.add_argument(
        "--source",
        type=Path,
        default=env_path("PIT_WIKI_SOURCE") or WIKI_ROOT,
        help="Existing pit.wiki checkout to consume.",
    )
    parser.add_argument(
        "--sdk",
        type=Path,
        help="Verify examples against executable tests in this SDK checkout.",
    )
    parser.add_argument(
        "--remote",
        action="store_true",
        help="Clone or refresh --repo into --cache-dir instead of --source.",
    )
    parser.add_argument(
        "--repo",
        default=os.environ.get("PIT_WIKI_REPO", DEFAULT_REPO),
        help="Git repository to clone when --remote is set.",
    )
    parser.add_argument(
        "--ref",
        default=os.environ.get("PIT_WIKI_REF", DEFAULT_REF),
        help="Git ref to fetch when --remote is set.",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=SITE_ROOT / ".cache" / "pit.wiki",
        help="Local clone cache used when --remote is set.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=SITE_ROOT / ".generated" / "docs",
        help="Ignored MkDocs docs_dir to write.",
    )
    parser.add_argument(
        "--static-dir",
        type=Path,
        default=SITE_ROOT / "docs",
        help="Portal-owned static files copied before wiki pages.",
    )
    return parser.parse_args()


def run(command: list[str], cwd: Path | None = None) -> None:
    subprocess.run(command, cwd=cwd, check=True)


def wiki_source(args: argparse.Namespace) -> Path:
    if not args.remote:
        source = args.source.expanduser().resolve()
        if not source.exists():
            raise FileNotFoundError(f"wiki source does not exist: {source}")
        return source

    cache_dir = args.cache_dir.expanduser().resolve()
    cache_dir.parent.mkdir(parents=True, exist_ok=True)
    if (cache_dir / ".git").exists():
        run(["git", "fetch", "--depth", "1", "origin", args.ref], cwd=cache_dir)
        run(["git", "checkout", "--detach", "FETCH_HEAD"], cwd=cache_dir)
    else:
        run(
            [
                "git",
                "clone",
                "--depth",
                "1",
                "--branch",
                args.ref,
                args.repo,
                str(cache_dir),
            ]
        )
    return cache_dir


def clean_output(output: Path) -> None:
    output = output.resolve()
    if output == SITE_ROOT or SITE_ROOT not in output.parents:
        raise ValueError(f"refusing to clean output outside .site: {output}")
    shutil.rmtree(output, ignore_errors=True)
    output.mkdir(parents=True, exist_ok=True)


def copy_static_files(static_dir: Path, output: Path) -> None:
    if not static_dir.exists():
        return
    for item in static_dir.iterdir():
        if item.name == ".DS_Store":
            continue
        destination = output / item.name
        if item.is_dir():
            shutil.copytree(item, destination, dirs_exist_ok=True)
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, destination)


def should_skip_source_path(relative_parts: tuple[str, ...]) -> bool:
    return any(
        part.startswith(".") or part in SKIPPED_SERVICE_PARTS for part in relative_parts
    )


def visible_wiki_files(source: Path) -> list[Path]:
    files: list[Path] = []
    for path in sorted(source.rglob("*")):
        if not path.is_file():
            continue
        relative_parts = path.relative_to(source).parts
        if should_skip_source_path(relative_parts):
            continue
        files.append(path)
    return files


def contains(source: list[str], block: list[str]) -> bool:
    return bool(block) and any(
        source[i : i + len(block)] == block
        for i, first in enumerate(source)
        if first == block[0]
    )


PythonBlock = tuple[set[str], list[str]]


def python_statements(nodes: list[ast.stmt]) -> PythonBlock:
    imports, body = set(), []
    for node in nodes:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            imports.add(ast.dump(node))
        else:
            body.append(ast.dump(node))
    return imports, body


@lru_cache(maxsize=16)
def python_scopes(mirror: str) -> tuple[set[str], set[str], list[PythonBlock]]:
    module = ast.parse(mirror)
    imports, _ = python_statements(module.body)
    classes = {ast.dump(node) for node in module.body if isinstance(node, ast.ClassDef)}
    tests = [
        python_statements(fn.body)
        for fn in module.body
        if isinstance(fn, ast.FunctionDef) and fn.name.startswith("test_")
    ]
    return imports, classes, tests


def python_matches(code: str, mirror: str) -> bool:
    shared, classes, tests = python_scopes(mirror)
    imports, body = python_statements(ast.parse(code).body)
    # A reusable policy class may live at module scope in the test file.
    statements = [stmt for stmt in body if stmt not in classes]
    if not statements:
        return bool(body) and imports <= shared
    return any(
        imports <= shared | local and contains(test, statements)
        for local, test in tests
    )


# Keep literals intact, including whitespace and comment delimiters inside strings.
TOKEN = re.compile(
    r"""//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|\x60[^\x60]*\x60|"""
    r"""\b\d[\d']*(?:\.\d+)?\w*|'(?:\\.|[^'\\])*'|\w+|"""
    r"===|!==|::|:=|=>|->|==|!=|<=|>=|&&|\|\||\+\+|--|[^\s]",
    re.DOTALL,
)
RUST_TOKEN = re.compile(r"""b?r(#*)".*?"\1|'\w+\b(?!')|""" + TOKEN.pattern, re.DOTALL)
RUST_NON_CALL_KEYWORDS = frozenset(
    "as break dyn else for if impl in let loop match move mut ref return unsafe where while yield".split()
)
CPP_INCLUDE = re.compile(r'^#include [<"](.+?)[>"]', re.MULTILINE)
CPP_DECL = re.compile(
    r"^(?:namespace \w+ = [^\n]+;|using [^;]+;|(?:struct |class ).*?^};|\[\[nodiscard\]\].*?^})",
    re.MULTILINE | re.DOTALL,
)
GO_IMPORT = re.compile(r"^import \(\n(.*?)^\)", re.MULTILINE | re.DOTALL)
TS_IMPORT = re.compile(r'^import \{([^}]+)\} from "([^"]+)";', re.MULTILINE)


@lru_cache(maxsize=64)
def tokens(text: str, pattern: re.Pattern[str] = TOKEN) -> list[str]:
    result = []
    for match in pattern.finditer(text):
        token = match[0]
        if token.startswith("/*") and pattern is RUST_TOKEN and "/*" in token[2:]:
            raise SyntaxError("nested Rust block comment")
        if not token.startswith(("//", "/*")):
            result.append(token)
    return result


@lru_cache(maxsize=64)
def rust_ts_tokens(language: str, text: str) -> list[str]:
    parts = tokens(text, RUST_TOKEN if language == "rust" else TOKEN)
    result = []
    groups: list[tuple[bool, set[str]]] = []
    for i, token in enumerate(parts):
        previous = parts[i - 1] if i else ""
        if token in {"(", "[", "{"}:
            call = token == "(" and (
                previous in {">", ")", "]", "!"}
                or (previous.isidentifier() and previous not in RUST_NON_CALL_KEYWORDS)
            )
            groups.append((call, set()))
        elif token in {")", "]", "}"} and groups:
            groups.pop()
        elif (
            token == ","
            and i > 0
            and previous not in {"(", "[", "{", "<", ","}
            and i + 1 < len(parts)
            and parts[i + 1] in {")", "]", "}", ">"}
        ):
            if language != "rust" or parts[i + 1] != ")" or not groups:
                continue
            call, markers = groups[-1]
            # A comma may belong to generic arguments or closure parameters.
            # Only an unambiguous earlier comma proves a multi-element tuple.
            if call or markers == {","}:
                continue
        if token in {",", "<", "|"} and groups:
            groups[-1][1].add(token)
        result.append(token)
    return result


@lru_cache(maxsize=64)
def split_ts_imports(text: str) -> tuple[set[tuple[str, str]], str]:
    imports = set()
    body = []
    start = 0
    for token in TOKEN.finditer(text):
        if token[0] != "import":
            continue
        match = TS_IMPORT.match(text, token.start())
        if match:
            names, module = match.groups()
            imports.update(
                (module, name.strip()) for name in names.split(",") if name.strip()
            )
            body.append(text[start : match.start()])
            start = match.end()
    body.append(text[start:])
    return imports, "".join(body)


def cpp_matches(code: str, mirror: str) -> bool:
    if not set(CPP_INCLUDE.findall(code)) <= set(CPP_INCLUDE.findall(mirror)):
        return False
    source = tokens(mirror)
    code = CPP_INCLUDE.sub("", code)
    declarations = [tokens(m[0]) for m in CPP_DECL.finditer(code)]
    body = tokens(CPP_DECL.sub("", code))
    if body[:5] == ["int", "main", "(", ")", "{"]:
        if body[-1] != "}" or len(body) == 6:
            return False
        body = body[5:-1]
    if body:
        declarations.append(["ASSERT_TRUE" if t == "assert" else t for t in body])
    return bool(declarations) and all(contains(source, block) for block in declarations)


def go_imports(text: str) -> set[str]:
    return {
        line.strip()
        for group in GO_IMPORT.findall(text)
        for line in group.splitlines()
        if line.strip()
    }


def go_matches(code: str, mirror: str) -> bool:
    shared = go_imports(mirror)
    same_package = re.search(r"^package openpit$", mirror, re.MULTILINE)
    if same_package:
        shared.add('"go.openpit.dev/openpit"')
    if not go_imports(code) <= shared:
        return False

    # Tests in package openpit use local names and testing.T instead of os.Exit.
    code = GO_IMPORT.sub("", code).removeprefix("package main\n")
    source = tokens(mirror)
    parts = []
    for token in tokens(code):
        if same_package and parts[-2:] == ["openpit", "."] and token[0].isupper():
            del parts[-2:]
        if token in {"Fatal", "Fatalf"} and parts[-2:] == ["log", "."]:
            parts[-2] = "t"
        parts.append(token)

    # Declarations are at file scope, the example runs inside a Test function.
    for i, token in enumerate(parts):
        if token == "func" and parts[i : i + 5] == ["func", "main", "(", ")", "{"]:
            return (
                parts[-1] == "}"
                and (not i or contains(source, parts[:i]))
                and contains(source, parts[i + 5 : -1])
            )
    return contains(source, parts)


MIRROR_PATHS = {
    "go": re.compile(r"bindings/go/examples_\w+_test\.go"),
    "cpp": re.compile(r"bindings/cpp/test/wiki/\w+_test\.cpp"),
    "python": re.compile(r"bindings/python/tests/integration/test_examples_\w+\.py"),
    "ts": re.compile(r"bindings/js/tests/[\w.]+\.test\.ts"),
    "rust": re.compile(r"crates/openpit/tests/examples_\w+\.rs"),
}
MIRROR_LINK = re.compile(
    r"<!-- Test mirror: https://github\.com/openpitkit/pit/blob/main/(\S+) -->"
)
FENCE = re.compile(r"^\x60{3}(\w*)[ \t]*$", re.MULTILINE)


def matches_example(language: str, code: str, mirror: str) -> bool:
    if language == "python":
        return python_matches(code, mirror)
    if language == "cpp":
        return cpp_matches(code, mirror)
    if language == "go":
        return go_matches(code, mirror)
    if language == "ts":
        imports, code = split_ts_imports(code)
        shared, _ = split_ts_imports(mirror)
        if not imports <= shared:
            return False
    if language in {"rust", "ts"}:
        block = rust_ts_tokens(language, code)
        if language == "ts" and not block:
            return bool(imports)
        return contains(rust_ts_tokens(language, mirror), block)
    raise ValueError(f"unsupported example language {language}")


def check_mirrors(source: Path, sdk: Path) -> int:
    """Compare published blocks to test sources without executing either."""
    sdk = sdk.resolve(strict=True)
    count = 0
    mirrors = {}
    for page in visible_wiki_files(source):
        if page.suffix != ".md":
            continue
        text = page.read_text(encoding="utf-8")
        links = {
            link.start(): link[1]
            for link in MIRROR_LINK.finditer(text)
            if any(pattern.fullmatch(link[1]) for pattern in MIRROR_PATHS.values())
        }
        fences = FENCE.finditer(text)
        for start in fences:
            language = start[1]
            if language not in MIRROR_PATHS:
                continue
            line = text.count("\n", 0, start.start()) + 1
            where = f"{page.relative_to(source)}:{line} ({language})"
            end = next(fences, None)
            if end is None or end[1]:
                raise ValueError(f"{where} expected a closing code fence")
            offset = text[: start.start()].rstrip().rfind("\n") + 1
            link = links.pop(offset, None)
            if not link or not MIRROR_PATHS[language].fullmatch(link):
                raise ValueError(f"{where} expected a Test mirror link to an SDK test")
            target = sdk / link
            if not target.is_file() or not target.resolve().is_relative_to(sdk):
                raise ValueError(f"{where} missing SDK test {link}")
            if target not in mirrors:
                mirrors[target] = target.read_text(encoding="utf-8")
            code = text[start.end() + 1 : end.start()]
            try:
                matches = matches_example(language, code, mirrors[target])
            except SyntaxError as exc:
                raise ValueError(
                    f"{where} invalid syntax in example or {link} ({exc})"
                ) from exc
            if not matches:
                raise ValueError(f"{where} example does not match {link}")
            count += 1
        if links:
            line = text.count("\n", 0, min(links)) + 1
            raise ValueError(f"{page.name}:{line} Test mirror has no matching example")
    if not count:
        raise ValueError("no mirrored SDK examples found")
    return count


def wiki_slugs(source: Path) -> set[str]:
    return {path.stem for path in visible_wiki_files(source) if path.suffix == ".md"}


def convert_markdown_links(content: str, slugs: set[str]) -> str:
    def convert_target(target: str) -> str:
        if target.startswith(("#", "/", "mailto:")) or ":" in target:
            return target
        path, separator, anchor = target.partition("#")
        if path in {"Home", "Home.md"}:
            return f"index.md{separator}{anchor}"
        if path in slugs:
            return f"{path}.md{separator}{anchor}"
        return target

    def markdown_replacement(match: re.Match[str]) -> str:
        label = match.group(1)
        target = match.group(2)
        title = match.group(3) or ""
        return f"[{label}]({convert_target(target)}{title})"

    def wiki_replacement(match: re.Match[str]) -> str:
        raw = match.group(1).strip()
        if "|" in raw:
            label, target = [part.strip() for part in raw.split("|", 1)]
        else:
            label, target = raw, raw
        path = target.partition("#")[0]
        if path not in slugs:
            return match.group(0)
        return f"[{label}]({convert_target(target)})"

    content = MARKDOWN_LINK_RE.sub(markdown_replacement, content)
    return WIKI_LINK_RE.sub(wiki_replacement, content)


def strip_canonical_callouts(content: str) -> str:
    return CANONICAL_CALLOUT_RE.sub("", content)


def first_heading(content: str, fallback: str) -> str:
    for line in content.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return fallback


def strip_markdown(text: str) -> str:
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"[*_>#]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def first_paragraph(content: str) -> str:
    paragraph: list[str] = []
    in_front_matter = False
    heading_seen = False

    for line in content.splitlines():
        stripped = line.strip()
        if stripped == "---" and not heading_seen and not paragraph:
            in_front_matter = not in_front_matter
            continue
        if in_front_matter:
            continue
        if stripped.startswith("<!--") and stripped.endswith("-->"):
            continue
        if stripped.startswith("# "):
            heading_seen = True
            continue
        if not heading_seen:
            continue
        if not stripped:
            if paragraph:
                break
            continue
        if stripped.startswith((">", "#", "-", "*", "```", "|")):
            if paragraph:
                break
            continue
        paragraph.append(stripped)

    return strip_markdown(" ".join(paragraph))


def summarize(text: str, limit: int = 155) -> str:
    if len(text) <= limit:
        return text
    shortened = text[: limit - 1].rsplit(" ", 1)[0].rstrip(".,;:")
    return f"{shortened}."


def has_front_matter(content: str) -> bool:
    if not content.startswith("---\n"):
        return False
    return "\n---\n" in content[4:]


def add_metadata(content: str, fallback_title: str) -> str:
    if has_front_matter(content):
        return content

    title = first_heading(content, fallback_title)
    description = summarize(first_paragraph(content))
    metadata = [f"title: {json.dumps(title)}"]
    if description:
        metadata.append(f"description: {json.dumps(description)}")
    return "---\n" + "\n".join(metadata) + "\n---\n\n" + content


def write_markdown(path: Path, destination: Path, slugs: set[str]) -> None:
    content = path.read_text(encoding="utf-8")
    content = strip_canonical_callouts(content)
    content = convert_markdown_links(content, slugs)
    content = add_metadata(content, path.stem.replace("-", " "))
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(content, encoding="utf-8")


def copy_wiki_files(source: Path, output: Path) -> None:
    slugs = wiki_slugs(source)
    markdown_count = 0
    for path in visible_wiki_files(source):
        relative = path.relative_to(source)
        if relative.name == "Home.md":
            relative = relative.with_name("index.md")
        destination = output / relative

        if path.suffix == ".md":
            write_markdown(path, destination, slugs)
            markdown_count += 1
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, destination)

    if markdown_count == 0:
        raise ValueError(f"no Markdown wiki pages found in {source}")


def source_metadata(source: Path) -> dict[str, str]:
    """Identify the wiki checkout used for the generated documentation."""
    revision = subprocess.check_output(
        ["git", "-C", str(source), "rev-parse", "HEAD"], text=True
    ).strip()
    status = subprocess.check_output(
        ["git", "-C", str(source), "status", "--porcelain", "--untracked-files=normal"],
        text=True,
    ).strip()
    if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision) is None:
        raise ValueError(f"invalid wiki source revision: {revision!r}")
    return {
        "revision": revision,
        "source_state": "working-tree" if status else "committed",
    }


def write_discovery_files(output: Path, metadata: dict[str, str]) -> None:
    """Extend the curated index with every prepared page and its text export."""
    index = output / "llms.txt"
    heading, _, introduction = index.read_text(encoding="utf-8").partition("\n")
    lines = [
        heading,
        "",
        f"Wiki source revision: `{metadata['revision']}`.",
        f"Source state: `{metadata['source_state']}`.",
        "Source repository: https://github.com/openpitkit/pit.wiki.git",
        "This is rolling development documentation, not a versioned SDK release.",
    ]
    if metadata["source_state"] == "working-tree":
        lines.append(
            "This local build includes uncommitted files; the revision identifies "
            "its base commit."
        )
    lines.extend([introduction.rstrip(), "", "## Complete page index", ""])
    for path in sorted(output.rglob("*.md")):
        relative = path.relative_to(output)
        route = relative.with_suffix("")
        if relative.name == "index.md":
            route = relative.parent
        route_text = "" if route == Path(".") else quote(route.as_posix()) + "/"
        content = path.read_text(encoding="utf-8")
        title = strip_markdown(first_heading(content, relative.stem.replace("-", " ")))
        text_url = SITE_URL + "markdown/" + quote(relative.as_posix())
        lines.append(f"- [{title}]({SITE_URL}{route_text}) | [Markdown]({text_url})")
    index.write_text("\n".join(lines) + "\n", encoding="utf-8")
    (output / "wiki-source.json").write_text(
        json.dumps(metadata, indent=2) + "\n", encoding="utf-8"
    )
    (output / "robots.txt").write_text(
        f"User-agent: *\nAllow: /\n\nSitemap: {SITE_URL}sitemap.xml\n",
        encoding="utf-8",
    )


def on_config(config):
    """Require source identity prepared before MkDocs loads the theme."""
    metadata = json.loads(
        (Path(config["docs_dir"]) / "wiki-source.json").read_text(encoding="utf-8")
    )
    if re.fullmatch(
        r"[0-9a-f]{40}|[0-9a-f]{64}", metadata["revision"]
    ) is None or metadata["source_state"] not in {"committed", "working-tree"}:
        raise ValueError("invalid prepared wiki source metadata")
    config["extra"]["wiki_source"] = metadata
    return config


def on_post_build(*, config) -> None:
    """Publish the same prepared Markdown that MkDocs rendered into HTML."""
    docs = Path(config["docs_dir"])
    output = Path(config["site_dir"]) / "markdown"
    for path in docs.rglob("*.md"):
        destination = output / path.relative_to(docs)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)


def main() -> int:
    args = parse_args()
    source = wiki_source(args)
    output = args.output.expanduser().resolve()
    metadata = source_metadata(source)

    if args.sdk is not None:
        count = check_mirrors(source, args.sdk.expanduser())
        print(f"verified {count} SDK examples")

    clean_output(output)
    copy_static_files(args.static_dir.expanduser().resolve(), output)
    copy_wiki_files(source, output)
    write_discovery_files(output, metadata)

    print(f"prepared wiki source from {source}")
    print(f"wrote MkDocs docs_dir to {output}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(1)
