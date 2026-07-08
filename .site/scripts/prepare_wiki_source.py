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
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path


SITE_ROOT = Path(__file__).resolve().parents[1]
WIKI_ROOT = SITE_ROOT.parent
DEFAULT_REPO = "https://github.com/openpitkit/pit.wiki.git"
DEFAULT_REF = "master"
SKIPPED_SERVICE_PARTS = {"site", "__pycache__"}

MARKDOWN_LINK_RE = re.compile(
    r"(?<!!)\[([^\]]+)\]\(([^)\s]+)(\s+\"[^\"]*\")?\)"
)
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
        part.startswith(".") or part in SKIPPED_SERVICE_PARTS
        for part in relative_parts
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


def wiki_slugs(source: Path) -> set[str]:
    return {
        path.stem for path in visible_wiki_files(source) if path.suffix == ".md"
    }


def convert_markdown_links(content: str, slugs: set[str]) -> str:
    def convert_target(target: str) -> str:
        if target.startswith(("#", "/", "mailto:")) or ":" in target:
            return target
        path, separator, anchor = target.partition("#")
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


def main() -> int:
    args = parse_args()
    source = wiki_source(args)
    output = args.output.expanduser().resolve()

    clean_output(output)
    copy_static_files(args.static_dir.expanduser().resolve(), output)
    copy_wiki_files(source, output)

    print(f"prepared wiki source from {source}")
    print(f"wrote MkDocs docs_dir to {output}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(1)
