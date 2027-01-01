#!/usr/bin/env python3
"""Build static related sale lists from index.html; dry run unless --write."""
import argparse
from dataclasses import dataclass
from html import escape
from html.parser import HTMLParser
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

SALE = re.compile(r"sale-\d{4}-\d{2}-\d{2}-[a-z0-9-]+\.html\Z")
START = "<!-- related-sales:start -->"
END = "<!-- related-sales:end -->"
MANAGED = re.compile(re.escape(START) + r".*?" + re.escape(END), re.S)
LEGACY = re.compile(r"<h2\b[^>]*>\s*다른 지금 열린 세일\s*</h2>\s*<ul\b[^>]*>[\s\S]*?</ul>", re.I)

@dataclass(frozen=True)
class Deal:
    path: str
    label: str
    ended: bool

class IndexParser(HTMLParser):
    """Only read the related-sale catalog inside section#open-sales."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.depth = 0
        self.sections = 0
        self.li = False
        self.href = None
        self.in_link = False
        self.link = []
        self.prefix = []
        self.rows = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "section":
            if self.depth:
                self.depth += 1
            elif attrs.get("id") == "open-sales":
                self.depth = 1
                self.sections += 1
        if not self.depth:
            return
        if tag == "li":
            if self.li:
                raise ValueError("Nested list item in catalog")
            self.li, self.href = True, None
            self.link, self.prefix = [], []
        elif tag == "a" and self.li:
            if self.href is not None:
                raise ValueError("Multiple links in catalog item")
            self.href = attrs.get("href", "")
            self.in_link = True

    def handle_data(self, data):
        if self.depth and self.li:
            (self.link if self.in_link else self.prefix).append(data)

    def handle_endtag(self, tag):
        if not self.depth:
            return
        if tag == "a":
            self.in_link = False
        elif tag == "li" and self.li:
            label = " ".join("".join(self.link).split())
            if not self.href or not SALE.fullmatch(self.href) or not label:
                raise ValueError(f"Invalid sale entry in index: {self.href!r}")
            self.rows.append(Deal(self.href, label, "「종료」" in "".join(self.prefix)))
            self.li, self.href, self.in_link = False, None, False
        elif tag == "section":
            self.depth -= 1

def get_catalog(root):
    parser = IndexParser()
    parser.feed((root / "index.html").read_text(encoding="utf-8"))
    parser.close()
    if parser.sections != 1 or parser.depth or parser.li or not parser.rows:
        raise ValueError("Expected one complete nonempty section#open-sales")
    paths = [x.path for x in parser.rows]
    if len(paths) != len(set(paths)):
        raise ValueError("Duplicate sale URL in index.html")
    actual = {p.name for p in root.glob("sale-*.html") if p.is_file()}
    if set(paths) != actual:
        raise ValueError(f"Catalog vs files mismatch: missing from index={sorted(actual - set(paths))}; nonexistent={sorted(set(paths) - actual)}")
    sm = ET.parse(root / "sitemap.xml")
    sitemap = [urlsplit(e.text or "").path.rsplit("/", 1)[-1] for e in sm.iter() if e.tag.rsplit("}", 1)[-1] == "loc"]
    sitemap_sales = [p for p in sitemap if SALE.fullmatch(p)]
    if len(sitemap_sales) != len(set(sitemap_sales)) or set(sitemap_sales) != actual:
        raise ValueError("sitemap.xml sale URLs must match catalog; update sitemap first")
    return parser.rows

def render(rows, self_path):
    other = [x for x in rows if x.path != self_path]
    raw = [START, '  <h2>다른 행사 보기</h2>',
           '  <p class="small">행사별 기간과 가격은 각 상세 페이지 및 공식 판매처에서 확인하세요.</p>']
    def group(entries, ended=False):
        if not entries:
            return
        if ended:
            raw.append('  <h3>목록에 종료 표시된 행사</h3>')
        raw.append("  <ul>")
        for x in entries:
            flag = "「종료」 " if x.ended else ""
            raw.append(f'    <li>{flag}<a href="{escape(x.path, quote=True)}">{escape(x.label)}</a></li>')
        raw.append("  </ul>")
    group([x for x in other if not x.ended])
    group([x for x in other if x.ended], ended=True)
    raw.append("  " + END)
    return "\n".join(raw)

def replace_block(source, output):
    managed = list(MANAGED.finditer(source))
    old = list(LEGACY.finditer(source))
    if managed:
        if len(managed) != 1 or old or source.count(START) != 1 or source.count(END) != 1:
            raise ValueError("Ambiguous managed related block")
        m = managed[0]
    elif not (START in source or END in source) and len(old) == 1:
        m = old[0]
    else:
        raise ValueError("Expected exactly one legacy or managed related block")
    return source[:m.start()] + output + source[m.end():]

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="apply to detail pages only")
    mode.add_argument("--check", action="store_true", help="exit 1 if links need refresh")
    args = ap.parse_args()
    root = args.root.resolve()
    try:
        rows = get_catalog(root)
        plan = {}
        for x in rows:
            p = root / x.path
            source = p.read_bytes().decode("utf-8")
            block = render(rows, x.path)
            if "\r\n" in source:
                block = block.replace("\n", "\r\n")
            updated = replace_block(source, block)
            if source != updated:
                plan[p] = updated.encode("utf-8")
        # All pages validated before touching any file.
        for p in plan:
            print(f"{'UPDATE' if args.write else 'WOULD UPDATE'} {p.name}")
        if args.write:
            for p, data in plan.items():
                p.write_bytes(data)
        print(f"{len(rows)} sale pages; {len(rows)-1} related links/page; {len(plan)} files {'updated' if args.write else 'need refresh'}.")
        return int(args.check and bool(plan))
    except (OSError, UnicodeError, ValueError, ET.ParseError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2

if __name__ == "__main__":
    sys.exit(main())
