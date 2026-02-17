#!/usr/bin/env python3
"""
Confluence Page Tree Importer

Recursively imports a Confluence page and ALL its descendants into a single
hierarchical Markdown file with a comprehensive Table of Contents.

Usage:
    Option 1 - Environment variables:
        export CONFLUENCE_URL=https://nubank.atlassian.net
        export CONFLUENCE_EMAIL=your-email@company.com
        export CONFLUENCE_API_TOKEN=your-api-token
        python3 confluence_import.py

    Option 2 - Command line arguments:
        python3 confluence_import.py --email your-email@company.com --token your-api-token

    Option 3 - For Cursor Cloud Agent, add these secrets in the Cursor Dashboard
               (Cloud Agents > Secrets):
        CONFLUENCE_EMAIL     - Your Atlassian account email
        CONFLUENCE_API_TOKEN - Your Atlassian API token

    Create an API token at:
        https://id.atlassian.com/manage-profile/security/api-tokens
"""

import os
import sys
import json
import time
import argparse
import requests
from datetime import datetime, timezone
from markdownify import markdownify as md
from bs4 import BeautifulSoup


def parse_args():
    parser = argparse.ArgumentParser(description="Import Confluence page tree to Markdown")
    parser.add_argument("--url", default=os.environ.get("CONFLUENCE_URL", "https://nubank.atlassian.net"),
                        help="Confluence base URL")
    parser.add_argument("--email", default=os.environ.get("CONFLUENCE_EMAIL", ""),
                        help="Atlassian account email")
    parser.add_argument("--token", default=os.environ.get("CONFLUENCE_API_TOKEN", ""),
                        help="Atlassian API token")
    parser.add_argument("--page-id", default="264684372371",
                        help="Root page ID to import")
    parser.add_argument("--output", default="confluence_page_tree.md",
                        help="Output file path")
    return parser.parse_args()


args = parse_args()

# Configuration
BASE_URL = args.url
EMAIL = args.email
API_TOKEN = args.token
ROOT_PAGE_ID = args.page_id
OUTPUT_FILE = args.output

# API endpoints
WIKI_REST_V1 = f"{BASE_URL}/wiki/rest/api"
WIKI_REST_V2 = f"{BASE_URL}/wiki/api/v2"

session = requests.Session()
if EMAIL and API_TOKEN:
    session.auth = (EMAIL, API_TOKEN)
session.headers.update({
    "Accept": "application/json",
    "Content-Type": "application/json",
})

# Stats
stats = {
    "total_pages": 0,
    "max_depth": 0,
    "errors": [],
}


def api_get(url, params=None, retries=3):
    """Make a GET request with retry logic."""
    for attempt in range(retries):
        try:
            resp = session.get(url, params=params, timeout=30)
            if resp.status_code == 200:
                return resp.json()
            elif resp.status_code == 429:
                wait = int(resp.headers.get("Retry-After", 5))
                print(f"  Rate limited. Waiting {wait}s...")
                time.sleep(wait)
                continue
            else:
                print(f"  API error {resp.status_code}: {resp.text[:200]}")
                if attempt < retries - 1:
                    time.sleep(2 ** attempt)
                    continue
                return None
        except requests.exceptions.RequestException as e:
            print(f"  Request error: {e}")
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
                continue
            return None
    return None


def get_page_content(page_id):
    """Fetch a single page with its body content."""
    url = f"{WIKI_REST_V1}/content/{page_id}"
    params = {
        "expand": "body.storage,version,space,ancestors,metadata.labels",
    }
    return api_get(url, params)


def get_child_pages(page_id, start=0, limit=100):
    """Fetch child pages of a given page."""
    url = f"{WIKI_REST_V1}/content/{page_id}/child/page"
    params = {
        "start": start,
        "limit": limit,
        "expand": "body.storage,version,metadata.labels",
    }
    return api_get(url, params)


def get_all_child_pages(page_id):
    """Fetch ALL child pages, handling pagination."""
    all_children = []
    start = 0
    limit = 100
    while True:
        result = get_child_pages(page_id, start=start, limit=limit)
        if result is None:
            stats["errors"].append(f"Failed to fetch children of page {page_id}")
            break
        results = result.get("results", [])
        all_children.extend(results)
        size = result.get("size", 0)
        if size < limit:
            break
        start += limit
        time.sleep(0.2)
    return all_children


def confluence_html_to_markdown(html_content):
    """Convert Confluence storage format HTML to Markdown."""
    if not html_content:
        return ""

    soup = BeautifulSoup(html_content, "html.parser")

    # Handle Confluence-specific macros
    for macro in soup.find_all("ac:structured-macro"):
        macro_name = macro.get("ac:name", "")

        if macro_name == "code" or macro_name == "noformat":
            body = macro.find("ac:plain-text-body")
            if body:
                lang = ""
                lang_param = macro.find("ac:parameter", {"ac:name": "language"})
                if lang_param:
                    lang = lang_param.get_text()
                code_text = body.get_text()
                new_tag = soup.new_tag("pre")
                code_tag = soup.new_tag("code", attrs={"class": f"language-{lang}"} if lang else {})
                code_tag.string = code_text
                new_tag.append(code_tag)
                macro.replace_with(new_tag)

        elif macro_name == "info" or macro_name == "note" or macro_name == "warning" or macro_name == "tip":
            body = macro.find("ac:rich-text-body")
            if body:
                prefix = {"info": "ℹ️ **Info:**", "note": "📝 **Note:**",
                          "warning": "⚠️ **Warning:**", "tip": "💡 **Tip:**"}.get(macro_name, "**Note:**")
                blockquote = soup.new_tag("blockquote")
                p_tag = soup.new_tag("p")
                p_tag.string = prefix
                blockquote.append(p_tag)
                for child in body.children:
                    blockquote.append(child.extract() if hasattr(child, 'extract') else child)
                macro.replace_with(blockquote)

        elif macro_name == "expand":
            title_param = macro.find("ac:parameter", {"ac:name": "title"})
            title = title_param.get_text() if title_param else "Details"
            body = macro.find("ac:rich-text-body")
            if body:
                details_tag = soup.new_tag("details")
                summary_tag = soup.new_tag("summary")
                summary_tag.string = title
                details_tag.append(summary_tag)
                for child in body.children:
                    details_tag.append(child.extract() if hasattr(child, 'extract') else child)
                macro.replace_with(details_tag)

        elif macro_name == "toc":
            macro.decompose()

        elif macro_name == "panel":
            body = macro.find("ac:rich-text-body")
            if body:
                blockquote = soup.new_tag("blockquote")
                for child in body.children:
                    blockquote.append(child.extract() if hasattr(child, 'extract') else child)
                macro.replace_with(blockquote)

    # Handle Confluence links
    for link in soup.find_all("ac:link"):
        page_ref = link.find("ri:page")
        if page_ref:
            title = page_ref.get("ri:content-title", "Link")
            link_body = link.find("ac:link-body") or link.find("ac:plain-text-link-body")
            display = link_body.get_text() if link_body else title
            a_tag = soup.new_tag("a", href="#")
            a_tag.string = display
            link.replace_with(a_tag)

    # Handle Confluence images
    for img in soup.find_all("ac:image"):
        attachment = img.find("ri:attachment")
        if attachment:
            filename = attachment.get("ri:filename", "image")
            img_tag = soup.new_tag("img", src=filename, alt=filename)
            img.replace_with(img_tag)

    # Handle emoticons
    for emoticon in soup.find_all("ac:emoticon"):
        name = emoticon.get("ac:name", "")
        emoji_map = {
            "smile": "😊", "sad": "😢", "cheeky": "😜", "laugh": "😂",
            "wink": "😉", "thumbs-up": "👍", "thumbs-down": "👎",
            "information": "ℹ️", "tick": "✅", "cross": "❌",
            "warning": "⚠️", "plus": "➕", "minus": "➖",
            "question": "❓", "light-on": "💡", "yellow-star": "⭐",
            "red-star": "🔴", "green-star": "🟢", "blue-star": "🔵",
        }
        emoticon.replace_with(emoji_map.get(name, f"[{name}]"))

    # Handle status macros
    for status in soup.find_all("ac:structured-macro", {"ac:name": "status"}):
        color_param = status.find("ac:parameter", {"ac:name": "colour"})
        title_param = status.find("ac:parameter", {"ac:name": "title"})
        title = title_param.get_text() if title_param else "STATUS"
        status.replace_with(f"**[{title}]**")

    # Handle user mentions
    for mention in soup.find_all("ri:user"):
        account_id = mention.get("ri:account-id", "")
        parent = mention.parent
        if parent:
            parent.replace_with(f"@user({account_id})")

    html_str = str(soup)

    # Convert to markdown
    markdown_text = md(
        html_str,
        heading_style="ATX",
        bullets="-",
        strip=["script", "style"],
        convert=["table", "thead", "tbody", "tr", "th", "td",
                 "p", "br", "h1", "h2", "h3", "h4", "h5", "h6",
                 "ul", "ol", "li", "a", "img", "strong", "em",
                 "code", "pre", "blockquote", "hr", "details", "summary"],
    )

    # Clean up extra whitespace while preserving code blocks
    lines = markdown_text.split("\n")
    cleaned = []
    in_code_block = False
    prev_blank = False
    for line in lines:
        if line.strip().startswith("```"):
            in_code_block = not in_code_block
            cleaned.append(line)
            prev_blank = False
            continue
        if in_code_block:
            cleaned.append(line)
            prev_blank = False
            continue
        if line.strip() == "":
            if not prev_blank:
                cleaned.append("")
                prev_blank = True
        else:
            cleaned.append(line)
            prev_blank = False

    return "\n".join(cleaned).strip()


def slugify(title):
    """Create an anchor-compatible slug from a title."""
    slug = title.lower().strip()
    slug = slug.replace(" ", "-")
    safe = ""
    for c in slug:
        if c.isalnum() or c == "-":
            safe += c
    while "--" in safe:
        safe = safe.replace("--", "-")
    return safe.strip("-")


class PageNode:
    """Represents a page in the tree."""
    def __init__(self, page_id, title, content_html, depth=0):
        self.page_id = page_id
        self.title = title
        self.content_html = content_html
        self.depth = depth
        self.children = []

    def __repr__(self):
        return f"PageNode({self.title}, depth={self.depth}, children={len(self.children)})"


def build_page_tree(page_id, depth=0, parent_title=""):
    """Recursively build the page tree."""
    indent = "  " * depth
    print(f"{indent}Fetching page {page_id}...")

    page_data = get_page_content(page_id)
    if page_data is None:
        stats["errors"].append(f"Failed to fetch page {page_id}")
        return None

    title = page_data.get("title", f"Page {page_id}")
    body = page_data.get("body", {}).get("storage", {}).get("value", "")

    print(f"{indent}  -> '{title}' (depth={depth})")

    node = PageNode(page_id, title, body, depth)
    stats["total_pages"] += 1
    stats["max_depth"] = max(stats["max_depth"], depth)

    # Fetch children
    children = get_all_child_pages(page_id)
    print(f"{indent}  -> Found {len(children)} child page(s)")

    for child_data in children:
        child_id = child_data.get("id")
        child_title = child_data.get("title", f"Page {child_id}")
        child_body = child_data.get("body", {}).get("storage", {}).get("value", "")

        child_node = PageNode(child_id, child_title, child_body, depth + 1)
        stats["total_pages"] += 1
        stats["max_depth"] = max(stats["max_depth"], depth + 1)

        print(f"{indent}    -> Child: '{child_title}' (depth={depth + 1})")

        # Recursively fetch grandchildren
        grandchildren = get_all_child_pages(child_id)
        print(f"{indent}      -> Found {len(grandchildren)} grandchild page(s)")

        if grandchildren:
            for gc_data in grandchildren:
                gc_id = gc_data.get("id")
                gc_subtree = build_page_tree(gc_id, depth + 2, child_title)
                if gc_subtree:
                    child_node.children.append(gc_subtree)
                time.sleep(0.1)

        node.children.append(child_node)
        time.sleep(0.1)

    return node


def generate_toc(node, lines=None, prefix=""):
    """Generate a table of contents from the page tree."""
    if lines is None:
        lines = []

    slug = slugify(node.title)
    indent = "  " * node.depth
    if node.depth == 0:
        lines.append(f"- [{node.title}](#{slug})")
    else:
        lines.append(f"{indent}- [{node.title}](#{slug})")

    for child in node.children:
        generate_toc(child, lines)

    return lines


def render_page_tree(node, sections=None):
    """Render the full page tree as markdown sections."""
    if sections is None:
        sections = []

    heading_level = min(node.depth + 1, 6)
    heading_prefix = "#" * heading_level

    section = []
    section.append(f"\n{'='*80}")
    section.append(f"{heading_prefix} {node.title}")
    section.append("")

    # Page metadata
    section.append(f"*Page ID: {node.page_id} | Depth: {node.depth}*")
    section.append("")

    # Convert and add content
    content = confluence_html_to_markdown(node.content_html)
    if content:
        section.append(content)
    else:
        section.append("*(No content on this page)*")
    section.append("")

    sections.append("\n".join(section))

    for child in node.children:
        render_page_tree(child, sections)

    return sections


def main():
    """Main entry point."""
    print("=" * 60)
    print("Confluence Page Tree Importer")
    print("=" * 60)
    print(f"Base URL: {BASE_URL}")
    print(f"Root Page ID: {ROOT_PAGE_ID}")
    print(f"Output: {OUTPUT_FILE}")
    print(f"Auth: {'Configured' if EMAIL and API_TOKEN else 'NOT CONFIGURED'}")
    print()

    if not EMAIL or not API_TOKEN:
        print("ERROR: Confluence credentials not configured!")
        print("Please set the following environment variables:")
        print("  CONFLUENCE_EMAIL     - Your Atlassian account email")
        print("  CONFLUENCE_API_TOKEN - Your Atlassian API token")
        print()
        print("You can create an API token at:")
        print("  https://id.atlassian.com/manage-profile/security/api-tokens")
        sys.exit(1)

    # Test connection
    print("Testing connection...")
    test = api_get(f"{WIKI_REST_V1}/content/{ROOT_PAGE_ID}", {"expand": "version"})
    if test is None:
        print("ERROR: Cannot connect to Confluence or access the root page.")
        print("Please verify your credentials and page permissions.")
        sys.exit(1)
    print(f"Connected! Root page: '{test.get('title', 'Unknown')}'")
    print()

    # Build the page tree
    print("Building page tree (recursive)...")
    print("-" * 40)
    root = build_page_tree(ROOT_PAGE_ID)
    print("-" * 40)
    print()

    if root is None:
        print("ERROR: Failed to build page tree.")
        sys.exit(1)

    # Generate output
    print(f"Generating markdown output...")
    print(f"  Total pages: {stats['total_pages']}")
    print(f"  Max depth: {stats['max_depth']}")
    if stats["errors"]:
        print(f"  Errors: {len(stats['errors'])}")
        for err in stats["errors"]:
            print(f"    - {err}")

    # Build the markdown document
    doc_lines = []

    # Header
    doc_lines.append(f"# Confluence Page Tree Import")
    doc_lines.append("")
    doc_lines.append(f"**Source:** {BASE_URL}/wiki")
    doc_lines.append(f"**Root Page ID:** {ROOT_PAGE_ID}")
    doc_lines.append(f"**Import Date:** {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}")
    doc_lines.append(f"**Total Pages Imported:** {stats['total_pages']}")
    doc_lines.append(f"**Maximum Tree Depth:** {stats['max_depth']}")
    doc_lines.append("")

    if stats["errors"]:
        doc_lines.append(f"**Import Errors:** {len(stats['errors'])}")
        for err in stats["errors"]:
            doc_lines.append(f"- {err}")
        doc_lines.append("")

    doc_lines.append("---")
    doc_lines.append("")

    # Table of Contents
    doc_lines.append("## Table of Contents")
    doc_lines.append("")
    toc_lines = generate_toc(root)
    doc_lines.extend(toc_lines)
    doc_lines.append("")
    doc_lines.append("---")
    doc_lines.append("")

    # Page content
    doc_lines.append("## Page Contents")
    doc_lines.append("")

    sections = render_page_tree(root)
    doc_lines.extend(sections)

    # Footer
    doc_lines.append("")
    doc_lines.append("---")
    doc_lines.append("")
    doc_lines.append(f"*End of import. {stats['total_pages']} pages imported across "
                     f"{stats['max_depth'] + 1} levels.*")

    # Write output
    output = "\n".join(doc_lines)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        f.write(output)

    print(f"\nDone! Output written to: {OUTPUT_FILE}")
    print(f"File size: {len(output):,} bytes")
    print(f"Total pages: {stats['total_pages']}")


if __name__ == "__main__":
    main()
