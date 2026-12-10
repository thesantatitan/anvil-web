"""Readies the built site for coding agents, which the web app serves it to over MCP: `instructions.md` goes in beside
the pages, and the site's Markdown, `llms.txt`, `llms-full.txt` and every page's copy, is made relative, so it reads
the same whichever address and port the box is reached at.
"""

import shutil
from pathlib import Path

from mkdocs.config.defaults import MkDocsConfig

INSTRUCTIONS = Path(__file__).resolve().parents[1] / "instructions.md"
INDEXES = ("llms.txt", "llms-full.txt")


def on_post_build(config: MkDocsConfig) -> None:
    site = Path(config.site_dir)
    site_url = config.site_url or ""
    if site_url:
        for path in [*site.rglob("*.md"), *(site / index for index in INDEXES)]:
            root = "../" * (len(path.relative_to(site).parts) - 1)
            path.write_bytes(path.read_bytes().replace(site_url.encode(), root.encode()))
    shutil.copyfile(src=INSTRUCTIONS, dst=site / INSTRUCTIONS.name)
