#!/usr/bin/env python3
r"""
ENEX  ->  Markdown converter for Obsidian  (formatting-preserving edition)

What changed vs. the old clean_export.py
----------------------------------------
The old script ended with `soup.get_text()`, which discarded every bit of
HTML structure -- that is why tables, bold/italic, headings and nested
lists all came out as flat text.

This version converts the Evernote markup to *real* Markdown:

  * Tables, bold/italic, headings, nested lists, links, blockquotes,
    inline + block code  -> preserved via `markdownify`
  * Evernote checkboxes  -> Markdown task lists   - [ ] / - [x]
  * Evernote code blocks -> fenced ``` ``` blocks
  * Evernote highlights  -> ==Obsidian highlights==
  * YAML frontmatter (title / created / updated / tags / source / author)
    so Obsidian gets real metadata and clickable tags
  * One shared, vault-level _resources folder (configurable)
  * Global content-hash dedup: an image pasted into 20 notes is stored once
  * Robust ENEX parsing via lxml.iterparse (no fragile line scanning)

Dependencies:
    pip install markdownify beautifulsoup4 lxml

Cross-platform: works on macOS, Linux, and Windows. The examples below
show both Unix-style and Windows paths; quote any path that contains
spaces.

Usage:
    python enex_to_obsidian.py [INPUT_DIR] [OUTPUT_DIR] [options]

    # defaults (./Evernote_Exports -> ./Obsidian_Vault)
    python enex_to_obsidian.py

    # macOS / Linux — explicit folders
    python enex_to_obsidian.py ~/EvernoteBackup ~/Vaults/Notes --link-style wikilink

    # Windows PowerShell — explicit folders (note the quoting for spaces)
    python enex_to_obsidian.py "C:\Evernote_Exports" "C:\Vaults\Obsidian" --link-style wikilink

    # other options
    python enex_to_obsidian.py in/ out/ --link-style wikilink --no-frontmatter

    python enex_to_obsidian.py --help

Recommended: always pass --link-style wikilink. It produces ![[name]]
embeds which Obsidian previews inline, and matches the format the
companion ocr-vault.py script expects.
"""

import os
import re
import base64
import hashlib
import argparse
import warnings
from datetime import datetime

from lxml import etree
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

try:
    from markdownify import markdownify as html_to_md
except ImportError:
    raise SystemExit(
        "Missing dependency. Run:\n\n"
        "    pip install markdownify beautifulsoup4 lxml\n"
    )

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

# --------------------------------------------------------------------------- #
#  Configuration  (all values below are DEFAULTS; override on the command line)
# --------------------------------------------------------------------------- #
VERSION    = "4.0.0"
INPUT_DIR  = "./Evernote_Exports"   # overridable: positional arg 1 / --input
OUTPUT_DIR = "./Obsidian_Vault"     # overridable: positional arg 2 / --output

# One shared folder at the vault root for every image / attachment.
RESOURCES_DIR = "_resources"        # overridable: --resources-dir

# "markdown"  -> ![alt](../_resources/file.png)   portable, works anywhere
# "wikilink"  -> ![[file.png]]                    Obsidian-native embeds
LINK_STYLE = "markdown"             # overridable: --link-style

WRITE_FRONTMATTER = True            # overridable: --no-frontmatter

# Rare sentinel tokens: they survive markdownify untouched (it never escapes
# these glyphs) and are swapped for real Markdown afterwards.
# NB: no underscores / markdown-special chars -- markdownify escapes those.
T_TODO_DONE = "\u27e6TODODONE\u27e7"
T_TODO_OPEN = "\u27e6TODOOPEN\u27e7"
T_HL        = "\u27e6HLMARK\u27e7"

MIME_MAP = {
    'image/jpeg': '.jpg', 'image/jpg': '.jpg', 'image/png': '.png',
    'image/gif': '.gif', 'image/webp': '.webp', 'image/bmp': '.bmp',
    'image/tiff': '.tiff', 'image/svg+xml': '.svg',
    'application/pdf': '.pdf', 'audio/wav': '.wav', 'audio/wave': '.wav',
    'audio/mpeg': '.mp3', 'audio/mp4': '.m4a', 'video/mp4': '.mp4',
    'application/zip': '.zip',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document': '.docx',
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': '.xlsx',
}

# Maps an Evernote resource content-hash -> filename already written to disk,
# so the same binary is never written twice across the whole vault.
GLOBAL_RESOURCES = {}


# --------------------------------------------------------------------------- #
#  Helpers
# --------------------------------------------------------------------------- #
def sanitize_readable(name):
    """Human-friendly name (keeps spaces). Used for notebook + note files."""
    if not name:
        return "Untitled"
    clean = re.sub(r'[\\/*?:"<>|]', "", str(name)).strip()
    clean = re.sub(r'\s+', " ", clean)
    return clean[:200] or "Untitled"


def sanitize_link_safe(name):
    """Link-safe name (spaces -> underscores). Used for asset filenames."""
    if not name:
        return "file"
    name = str(name).replace(" ", "_")
    clean = re.sub(r'[\\/*?:"<>|]', "", name).strip()
    clean = re.sub(r'_{2,}', "_", clean)
    return clean[:200].strip("_") or "file"


def enex_ts_to_iso(ts):
    """'20230115T143000Z' -> '2023-01-15T14:30:00' (Obsidian / Dataview)."""
    if not ts:
        return None
    try:
        return datetime.strptime(ts.strip(), "%Y%m%dT%H%M%SZ").strftime(
            "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None


def sanitize_tag(tag):
    """Obsidian tags can't contain spaces; nest with '-' instead."""
    tag = re.sub(r'\s+', '-', str(tag).strip())
    tag = re.sub(r'[^\w/\-]', '', tag)
    return tag.strip('/-')


def _yaml_scalar(value):
    s = str(value)
    if s == '' or s.strip() != s or re.search(r'[:#\[\]{}",\n&*!|>%@`]', s):
        return '"' + s.replace('\\', '\\\\').replace('"', '\\"').replace('\n', ' ') + '"'
    return s


def build_frontmatter(meta):
    lines = ["---"]
    for key in ("title", "created", "updated", "source", "author"):
        val = meta.get(key)
        if val:
            lines.append(f"{key}: {_yaml_scalar(val)}")
    tags = meta.get("tags") or []
    if tags:
        lines.append("tags:")
        for t in tags:
            lines.append(f"  - {t}")
    lines.append("---\n")
    return "\n".join(lines)


def make_link(filename, is_image):
    if LINK_STYLE == "wikilink":
        # Obsidian embeds images and most attachments with ![[ ]]
        return f"![[{filename}]]"
    rel = f"../{RESOURCES_DIR}/{filename}"
    if is_image:
        return f"![{filename}]({rel})"
    return f"\U0001F4CE [{filename}]({rel})"


# --------------------------------------------------------------------------- #
#  Resource extraction
# --------------------------------------------------------------------------- #
def extract_resources(note, resources_abs_dir):
    """Decode every <resource>, write once (global dedup), return hash->info."""
    resource_map = {}
    for i, res in enumerate(note.findall('resource')):
        data_tag = res.find('data')
        if data_tag is None or not data_tag.text:
            continue

        raw = base64.b64decode(re.sub(r'\s+', '', data_tag.text))
        res_hash = hashlib.md5(raw).hexdigest()  # matches en-media @hash

        mime = (res.findtext('mime') or 'application/octet-stream').lower().strip()
        is_image = mime.startswith('image/')
        ext = MIME_MAP.get(mime, '.bin')

        attr = res.find('resource-attributes')
        orig = (attr.findtext('file-name') if attr is not None else "") or ""
        orig = orig.strip() or f"file_{i}{ext}"
        if not os.path.splitext(orig)[1]:
            orig += ext
        clean_orig = sanitize_link_safe(orig)

        if res_hash in GLOBAL_RESOURCES:
            filename = GLOBAL_RESOURCES[res_hash]          # reuse, skip write
        else:
            filename = f"{res_hash[:12]}_{clean_orig}"
            if len(filename) > 200:
                stem, e = os.path.splitext(filename)
                filename = stem[:200 - len(e)] + e
            with open(os.path.join(resources_abs_dir, filename), 'wb') as fh:
                fh.write(raw)
            GLOBAL_RESOURCES[res_hash] = filename

        resource_map[res_hash] = {'filename': filename, 'is_image': is_image}
    return resource_map


# --------------------------------------------------------------------------- #
#  ENML  ->  Markdown
# --------------------------------------------------------------------------- #
def enml_to_markdown(content_xml, resource_map):
    if not content_xml:
        return ""

    soup = BeautifulSoup(content_xml, 'html.parser')
    root = soup.find('en-note') or soup

    # 1. <en-media> -> safe token. The real link (Markdown relative path OR
    #    Obsidian ![[wikilink]]) is built by make_link() and substituted back
    #    in AFTER markdownify, so filenames with underscores/dots are never
    #    mangled by markdownify's escaping, and wikilink mode works correctly.
    embed_tokens = {}
    for n, media in enumerate(root.find_all('en-media')):
        info = resource_map.get(media.get('hash'))
        if not info:
            media.replace_with('')
            continue
        token = f"\u27e6EMB{n}\u27e7"
        embed_tokens[token] = make_link(info['filename'], info['is_image'])
        media.replace_with(token)

    # 1b. Headerless tables: promote first row's <td> to <th> so the
    #     Markdown table gets a proper header instead of an empty one.
    for table in root.find_all('table'):
        if table.find('th'):
            continue
        first_row = table.find('tr')
        if first_row is None:
            continue
        for td in first_row.find_all('td', recursive=False):
            td.name = 'th'

    # 2. <en-todo> -> token (keeps any surrounding list structure intact)
    for todo in root.find_all('en-todo'):
        done = str(todo.get('checked', 'false')).lower() == 'true'
        todo.replace_with(T_TODO_DONE if done else T_TODO_OPEN)

    # 3. Evernote code blocks -> <pre><code> -> fenced block
    for el in root.find_all(style=re.compile(r'en-codeblock\s*:\s*true', re.I)):
        pre = soup.new_tag('pre')
        code = soup.new_tag('code')
        code.string = el.get_text("\n")
        pre.append(code)
        el.replace_with(pre)

    # 4. Highlight spans -> ==text== (wrap children, keep inner formatting)
    HL_RE = re.compile(r'(background-color|--en-highlight)', re.I)
    WHITE_RE = re.compile(
        r'background-color:\s*(#fff(fff)?|white|transparent|rgb\(\s*255,\s*255,\s*255\s*\))',
        re.I)
    for span in root.find_all('span'):
        style = span.get('style') or ''
        if HL_RE.search(style) and not WHITE_RE.search(style):
            if span.get_text().strip():
                span.insert(0, T_HL)
                span.append(T_HL)
        span.unwrap()

    md = html_to_md(str(root), heading_style="ATX", bullets="-")
    for token, link in embed_tokens.items():
        md = md.replace(token, link)
    return _postprocess(md)


def _postprocess(md):
    out = []
    for line in md.split('\n'):
        if T_TODO_DONE in line or T_TODO_OPEN in line:
            stripped = line.lstrip()
            indent = line[:len(line) - len(stripped)]
            stripped = re.sub(r'^(?:[-*+]|\d+\.)\s+', '', stripped)
            if T_TODO_DONE in stripped:
                box = "- [x] "
                stripped = stripped.replace(T_TODO_DONE, '')
            else:
                box = "- [ ] "
                stripped = stripped.replace(T_TODO_OPEN, '')
            out.append(f"{indent}{box}{stripped.strip()}")
        else:
            out.append(line)
    md = "\n".join(out).replace(T_HL, "==")
    md = re.sub(r'[ \t]+\n', '\n', md)      # trailing whitespace
    md = re.sub(r'\n{3,}', '\n\n', md)      # collapse blank runs
    return md.strip()


# --------------------------------------------------------------------------- #
#  Note + Notebook processing
# --------------------------------------------------------------------------- #
def process_note(note, nb_path, resources_abs_dir, count):
    try:
        title = (note.findtext('title') or f"Note_{count}").strip()
        resource_map = extract_resources(note, resources_abs_dir)
        body = enml_to_markdown(note.findtext('content'), resource_map)

        meta = {
            "title": title,
            "created": enex_ts_to_iso(note.findtext('created')),
            "updated": enex_ts_to_iso(note.findtext('updated')),
            "tags": sorted({sanitize_tag(t.text) for t in note.findall('tag')
                            if t.text and sanitize_tag(t.text)}),
        }
        na = note.find('note-attributes')
        if na is not None:
            meta["source"] = na.findtext('source-url')
            meta["author"] = na.findtext('author')

        fname = sanitize_readable(title)
        path = os.path.join(nb_path, f"{fname}.md")
        n = 2
        while os.path.exists(path):                       # avoid clobbering
            path = os.path.join(nb_path, f"{fname} ({n}).md")
            n += 1

        parts = []
        if WRITE_FRONTMATTER:
            parts.append(build_frontmatter(meta))
        parts.append(f"# {title}\n")
        parts.append(body)

        with open(path, 'w', encoding='utf-8') as fh:
            fh.write("\n".join(parts).strip() + "\n")
    except Exception as e:
        print(f"  [!] Error on note {count} ('{title}'): {e}")


def process_enex(filepath, resources_abs_dir):
    nb_name = sanitize_readable(os.path.basename(filepath)[:-5])
    print(f"\n[{VERSION}] >>> Notebook: {nb_name}")
    nb_path = os.path.join(OUTPUT_DIR, nb_name)
    os.makedirs(nb_path, exist_ok=True)

    parser = etree.XMLParser(recover=True, huge_tree=True,
                             resolve_entities=False, load_dtd=False,
                             no_network=True)
    count = 0
    context = etree.iterparse(filepath, events=('end',), tag='note',
                              recover=True, huge_tree=True,
                              resolve_entities=False, load_dtd=False,
                              no_network=True)
    for _, note in context:
        count += 1
        process_note(note, nb_path, resources_abs_dir, count)
        note.clear()                                     # free memory
        while note.getprevious() is not None:
            del note.getparent()[0]
    print(f"    {count} note(s) converted.")


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        prog="enex_to_obsidian.py",
        description="Convert Evernote .enex exports into a formatting-"
                    "preserving Obsidian vault.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("input_dir", nargs="?", default=INPUT_DIR,
                   help="Folder containing .enex files")
    p.add_argument("output_dir", nargs="?", default=OUTPUT_DIR,
                   help="Folder to write the Obsidian vault into")
    p.add_argument("-i", "--input", dest="input_opt", metavar="DIR",
                   help="Alternative to the positional input_dir")
    p.add_argument("-o", "--output", dest="output_opt", metavar="DIR",
                   help="Alternative to the positional output_dir")
    p.add_argument("--resources-dir", default=RESOURCES_DIR, metavar="NAME",
                   help="Vault-relative folder name for images/attachments")
    p.add_argument("--link-style", choices=("markdown", "wikilink"),
                   default=LINK_STYLE,
                   help="How embedded assets are linked")
    p.add_argument("--no-frontmatter", action="store_true",
                   help="Skip the YAML frontmatter block")
    p.add_argument("--version", action="version",
                   version=f"%(prog)s {VERSION}")

    a = p.parse_args(argv)
    # --input/--output (if given) take precedence over the positionals
    a.input_dir = a.input_opt or a.input_dir
    a.output_dir = a.output_opt or a.output_dir
    return a


def main(argv=None):
    global INPUT_DIR, OUTPUT_DIR, RESOURCES_DIR, LINK_STYLE, WRITE_FRONTMATTER
    args = parse_args(argv)
    INPUT_DIR         = args.input_dir
    OUTPUT_DIR        = args.output_dir
    RESOURCES_DIR     = args.resources_dir
    LINK_STYLE        = args.link_style
    WRITE_FRONTMATTER = not args.no_frontmatter

    if not os.path.isdir(INPUT_DIR):
        raise SystemExit(f"Input folder not found: {INPUT_DIR}")
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    resources_abs_dir = os.path.join(OUTPUT_DIR, RESOURCES_DIR)
    os.makedirs(resources_abs_dir, exist_ok=True)

    enex_files = sorted(f for f in os.listdir(INPUT_DIR)
                        if f.lower().endswith(".enex"))
    if not enex_files:
        raise SystemExit(f"No .enex files in {INPUT_DIR}")

    print(f"[{VERSION}] {INPUT_DIR}  ->  {OUTPUT_DIR}")
    for f in enex_files:
        process_enex(os.path.join(INPUT_DIR, f), resources_abs_dir)

    print(f"\n*** Done (v{VERSION}). "
          f"{len(GLOBAL_RESOURCES)} unique asset(s) in {RESOURCES_DIR}/ ***")


if __name__ == "__main__":
    main()