#!/usr/bin/env python3
r"""
ocr_vault.py — OCR PDF and image attachments in an Obsidian vault and inline
the extracted text as collapsible callouts in the host .md files.

Strategy:
  - Walk the vault for .md files
  - Convert plain links to supported attachments into embeds, both
    Markdown and Obsidian wikilink styles:
        [foo.pdf](path/foo.pdf)  -->  ![foo.pdf](path/foo.pdf)
        [[foo.pdf]]              -->  ![[foo.pdf]]
    (Disable with --no-convert-links if you don't want this.)
  - Find every embed, Markdown ![alt](path.ext) AND Obsidian wikilink
    ![[path-or-name.ext]] (with #fragment / |alias stripped)
  - Resolve each embed to a file on disk: explicit path first (note- then
    vault-relative), then a vault-wide basename index so bare wikilinks
    like ![[IMG-1234.pdf]] are found wherever they live under _resources.
    Remote http(s) embeds are skipped (not errored).
  - For PDFs:
      1. Run OCRmyPDF in place with --skip-text (idempotent: PDFs that
         already have a text layer are left alone)
      2. Extract the resulting text with pypdf
      3. If the yield is < MIN_CHARS_PER_PAGE (likely handwriting or a scan
         that Tesseract couldn't read), fall back to Mistral OCR
  - For images (incl. reMarkable handwriting photos): send to Mistral OCR
  - Insert the result as a collapsible <details> block directly under the
    embed line so Obsidian search / OmniSearch picks it up

Idempotent: re-running skips embeds that already have an OCR block, and
the link->embed conversion ignores already-embedded files.

Requirements (cross-platform — works on macOS, Linux, Windows):
  System: Tesseract OCR and Ghostscript must be installed and on PATH
    (OCRmyPDF needs them at runtime).
      macOS:    brew install ocrmypdf       (pulls tesseract + ghostscript)
      Linux:    sudo apt install ocrmypdf   (Debian/Ubuntu)
      Windows:  install Tesseract from https://github.com/UB-Mannheim/tesseract/wiki
                and Ghostscript from https://www.ghostscript.com/releases/
                then: pip install ocrmypdf

  Python deps (use a virtualenv; works the same everywhere):
      python -m pip install -U pypdf mistralai ocrmypdf

  Mistral API key — choose ONE of:
      (a) Pass on the command line:  --mistral-api-key YOUR_KEY
      (b) Set an environment variable named MISTRAL_API_KEY:
            macOS/Linux (bash/zsh):
              echo 'export MISTRAL_API_KEY="your_key_here"' >> ~/.zshenv
              source ~/.zshenv
            Windows PowerShell (current session only):
              $env:MISTRAL_API_KEY = "your_key_here"
            Windows PowerShell (persistent, user-level):
              [Environment]::SetEnvironmentVariable("MISTRAL_API_KEY","your_key","User")

  Without a key the script can still use the local OCRmyPDF path for PDFs,
  but image OCR and the Mistral fallback for low-yield PDFs will fail.

Usage examples (substitute your own vault path):

  macOS / Linux:
    python3 ocr_vault.py --vault "/Users/you/Obsidian/MyVault" --test
    python3 ocr_vault.py --vault "/Users/you/Obsidian/MyVault"
    python3 ocr_vault.py --vault "/home/you/Obsidian/MyVault" --force-mistral
    python3 ocr_vault.py --vault "/Users/you/Obsidian/MyVault" --limit 50

  Windows PowerShell (quote paths containing spaces):
    python ocr_vault.py --vault "C:\Vaults\Obsidian" --test
    python ocr_vault.py --vault "C:\Vaults\Obsidian"
    python ocr_vault.py --vault "C:\Vaults\Obsidian" --force-mistral
    python ocr_vault.py --vault "C:\Vaults\Obsidian" --limit 50

Note: production mode rewrites your PDFs in place (OCRmyPDF adds a text
layer; --skip-text makes it idempotent but it still rewrites the file).
Back up the vault, then do --test, then --limit 5, before a full run.
"""

from __future__ import annotations

import argparse
import base64
import logging
import os
import re
import shutil
import sys
import tempfile
import warnings
from pathlib import Path
from typing import Optional
from urllib.parse import unquote

# ---- Third-party imports with helpful error messages ----
try:
    import ocrmypdf
except ImportError as e:
    print(f"ocrmypdf import failed: {e}", file=sys.stderr)
    print("Install with: python -m pip install ocrmypdf", file=sys.stderr)
    print("You will also need Tesseract and Ghostscript installed system-wide.", file=sys.stderr)
    sys.exit(1)

try:
    import pypdf
except ImportError as e:
    print(f"pypdf import failed: {e}", file=sys.stderr)
    print("Install with: python -m pip install pypdf", file=sys.stderr)
    sys.exit(1)

# The mistralai SDK moved the Mistral class between major versions:
#   v1.x  ->  from mistralai import Mistral
#   v2.x  ->  from mistralai.client import Mistral
# Try both so the script works regardless of which is installed. (v0.x,
# which exposed `MistralClient`, is intentionally NOT supported — its OCR
# API is different from the calls this script makes.)
try:
    from mistralai import Mistral  # mistralai v1.x
except ImportError:
    try:
        from mistralai.client import Mistral  # mistralai v2.x
    except ImportError as e:
        print(f"mistralai import failed: {e}", file=sys.stderr)
        print("Install/upgrade with: python -m pip install -U mistralai", file=sys.stderr)
        print("Then check the version: python -m pip show mistralai", file=sys.stderr)
        print("This script's Mistral calls target the v1.x / v2.x OCR API.", file=sys.stderr)
        sys.exit(1)


# pikepdf (an OCRmyPDF dependency) emits a noisy UserWarning whenever a PDF
# has metadata fields that can't be cleanly mapped to XMP, which is most
# real-world PDFs. The warnings are harmless — silence them so the log only
# shows actual problems.
warnings.filterwarnings("ignore", category=UserWarning, module=r"pikepdf.*")


# ---- Configuration ----
PDF_EXTS = {".pdf"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".tiff", ".tif", ".bmp", ".heic"}
SUPPORTED_EXTS = PDF_EXTS | IMAGE_EXTS

# Embed regex matches Markdown image-style embeds: ![alt](path.ext)
EMBED_PATTERN = re.compile(
    r"!\[([^\]]*)\]\(([^)]+\.(?:pdf|png|jpe?g|gif|webp|tiff?|bmp|heic))\)",
    re.IGNORECASE,
)

# Plain-link regex: matches [alt](path.ext) but NOT ![alt](path.ext).
# The (?<!!) negative lookbehind makes sure we ignore existing embeds.
LINK_TO_EMBED_PATTERN = re.compile(
    r"(?<!!)\[([^\]]*)\]\(([^)]+\.(?:pdf|png|jpe?g|gif|webp|tiff?|bmp|heic))\)",
    re.IGNORECASE,
)

# Obsidian wikilink EMBED:  ![[path/or/name.ext]] , optionally with a
# trailing #heading / #page=N and/or |alias which we strip. This is the
# dominant form in ENEX-exported vaults (Yarle etc.), e.g.
#   ![[a28e6b69bbab_Bentley-T2.pdf]]
#   ![[_resources/5. Archive/Foo/IMG-1234.pdf]]
#   ![[scan.jpg|caption]]
_WIKI_EXTS = r"(?:pdf|png|jpe?g|gif|webp|tiff?|bmp|heic)"
WIKILINK_EMBED_PATTERN = re.compile(
    r"!\[\[\s*([^\]|#]+?\." + _WIKI_EXTS + r")\s*(?:#[^\]|]*)?\s*(?:\|[^\]]*)?\]\]",
    re.IGNORECASE,
)
# Obsidian wikilink LINK (no leading '!'): [[name.ext]]. Converted to an
# embed so it can be OCR'd, mirroring the Markdown link->embed behaviour.
WIKILINK_TO_EMBED_PATTERN = re.compile(
    r"(?<!!)\[\[\s*([^\]|#]+?\." + _WIKI_EXTS + r")(\s*(?:#[^\]|]*)?\s*(?:\|[^\]]*)?)\]\]",
    re.IGNORECASE,
)

# Sentinel returned by resolve_attachment() for remote http(s) embeds so the
# caller can count them as "skipped (remote)" rather than as errors.
REMOTE_EMBED = object()

# Below this average chars-per-page, fall back from OCRmyPDF to Mistral
MIN_CHARS_PER_PAGE = 100

# Markers we use to find existing OCR blocks and skip them on re-runs.
# PRIMARY is now the Obsidian foldable-callout form, which renders
# reliably in both reading and live-preview modes. The <details>/<summary>
# form is from earlier output and is still RECOGNISED (not produced) so
# re-runs over a vault processed by an older build don't duplicate work.
CALLOUT_MARKER_PREFIX = "> [!note]- OCR text:"
LEGACY_DETAILS_SUMMARY_PREFIX = "<summary>OCR text:"
# Back-compat aliases (other code references the old names).
SUMMARY_MARKER_PREFIX = LEGACY_DETAILS_SUMMARY_PREFIX
LEGACY_CALLOUT_MARKER_PREFIX = CALLOUT_MARKER_PREFIX

TEST_NOTE_LIMIT = 5


# ---- Logging ----
def setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    # ocrmypdf is chatty at INFO level; turn it down unless verbose
    if not verbose:
        logging.getLogger("ocrmypdf").setLevel(logging.WARNING)
        logging.getLogger("pdfminer").setLevel(logging.ERROR)


# ---- File / link discovery ----
# Name of the test-mode output dir. It now lives INSIDE the vault, so both
# the note walk and the attachment index must skip it — otherwise a later
# run would treat the mirrored test copies as real notes and, worse, fold
# the mirrored attachments into the basename index, making every duplicated
# filename ambiguous.
TEST_OUTPUT_DIRNAME = "ocr_test_output"


def find_markdown_files(vault: Path) -> list[Path]:
    return sorted(
        p for p in vault.rglob("*.md")
        if p.is_file() and TEST_OUTPUT_DIRNAME not in p.relative_to(vault).parts
    )


def find_embeds(md_text: str) -> list[tuple[str, str, int]]:
    """Return list of (alt_text, path, line_index) for every supported embed,
    ignoring anything inside a <details> block. Mistral's OCR output often
    contains references like ![img-0.jpeg](img-0.jpeg) for images embedded
    within source PDFs — these aren't files on disk and shouldn't be picked
    up as embeds when the script re-runs over an already-processed note."""
    embeds: list[tuple[str, str, int]] = []
    inside_details = False
    for i, line in enumerate(md_text.splitlines()):
        lower = line.strip().lower()
        if lower.startswith("<details"):
            inside_details = True
            continue
        if inside_details:
            if "</details>" in lower:
                inside_details = False
            continue
        # Markdown-style embeds: ![alt](path.ext)
        for m in EMBED_PATTERN.finditer(line):
            embeds.append((m.group(1), m.group(2), i))
        # Obsidian wikilink embeds: ![[path-or-name.ext]] (alias/#frag stripped
        # by the regex). alt is unused downstream (the OCR block is keyed on
        # the resolved filename), so pass the raw target as the "alt" too.
        for m in WIKILINK_EMBED_PATTERN.finditer(line):
            target = m.group(1).strip()
            embeds.append((target, target, i))
    return embeds


def convert_links_to_embeds(md_text: str) -> tuple[str, int]:
    """
    Convert plain Markdown links to supported attachments into embeds:
        [foo.pdf](_assets/foo.pdf)  -->  ![foo.pdf](_assets/foo.pdf)

    Existing embeds (lines that already start with '!') are left alone via
    the negative-lookbehind in LINK_TO_EMBED_PATTERN.

    Returns the new text and the count of conversions.

    Note: this is a plain regex pass. It will also "convert" link syntax
    that appears inside fenced code blocks or backtick spans. If you have
    notes that contain literal markdown link examples in code blocks for
    a supported file extension, run with --no-convert-links and convert
    by hand instead.
    """
    new_text, n_md = LINK_TO_EMBED_PATTERN.subn(r"![\1](\2)", md_text)
    # Also turn plain Obsidian wikilinks [[name.ext]] into embeds ![[name.ext]],
    # preserving any #fragment / |alias that followed the name.
    new_text, n_wiki = WIKILINK_TO_EMBED_PATTERN.subn(r"![[\1\2]]", new_text)
    return new_text, n_md + n_wiki


def has_existing_ocr_block(md_lines: list[str], embed_line_idx: int, attachment_name: str) -> bool:
    """True if an OCR block for this filename already follows the embed line.

    Recognises BOTH output formats so re-runs never duplicate work:
      * current  : > [!note]- OCR text: <name>      (Obsidian callout)
      * legacy   : <details> / <summary>OCR text: <name></summary>

    Scans a small window after the embed, tolerating leading blank lines and
    a <details> opener line before the marker.
    """
    callout_marker = f"{CALLOUT_MARKER_PREFIX} {attachment_name}"
    details_summary_marker = f"{LEGACY_DETAILS_SUMMARY_PREFIX} {attachment_name}"
    for i in range(embed_line_idx + 1, min(embed_line_idx + 6, len(md_lines))):
        stripped = md_lines[i].strip()
        if not stripped:
            continue  # blank line between embed and block — keep looking
        if stripped.startswith(callout_marker):
            return True
        if stripped.startswith(details_summary_marker):
            return True
        if stripped.startswith("<details"):
            continue  # legacy opener; the summary is on a following line
        # Hit some other, unrelated content first — no existing block here
        return False
    return False


def build_attachment_index(vault: Path) -> dict[str, list[Path]]:
    """Walk the whole vault ONCE and map lowercased basename -> list of
    matching file paths, for every supported attachment. Obsidian wikilinks
    are very often bare filenames (![[IMG-1234.pdf]]) that Obsidian resolves
    by searching the entire vault; we replicate that with this index instead
    of guessing relative paths. Built once and reused for every note."""
    index: dict[str, list[Path]] = {}
    for p in vault.rglob("*"):
        if not (p.is_file() and p.suffix.lower() in SUPPORTED_EXTS):
            continue
        if TEST_OUTPUT_DIRNAME in p.relative_to(vault).parts:
            continue  # never index our own mirrored test copies
        index.setdefault(p.name.lower(), []).append(p)
    return index


def resolve_attachment(
    md_path: Path,
    embed_path: str,
    vault: Path,
    index: Optional[dict[str, list[Path]]] = None,
) -> Optional[object]:
    """Resolve an embed to a file on disk.

    Returns a Path if found, the REMOTE_EMBED sentinel for http(s) targets,
    or None if it genuinely can't be located.

    Resolution order:
      1. Remote URL  -> REMOTE_EMBED (caller skips, doesn't error)
      2. Explicit path, note-relative then vault-relative (raw and %-decoded)
      3. Bare-name lookup in the vault-wide index. If the name is unique we
         use it; if several files share the name we pick the first
         deterministically and warn (the user wants the OCR text inlined
         regardless — duplicates under a single _resources tree are either
         the same file or close enough).
    """
    target = embed_path.strip()
    low = target.lower()
    if low.startswith("http://") or low.startswith("https://"):
        return REMOTE_EMBED

    # Try the literal string and a percent-decoded variant (Markdown links
    # may be %20-encoded; wikilinks usually are not).
    for cand_str in {target, unquote(target)}:
        cand_str = cand_str.lstrip("/").replace("\\", "/")
        for base in (md_path.parent, vault):
            candidate = (base / cand_str).resolve()
            if candidate.is_file():
                return candidate

    # Bare-name (or wrong-path) fallback via the vault-wide index.
    if index is not None:
        name = Path(unquote(target).replace("\\", "/")).name.lower()
        matches = index.get(name, [])
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            chosen = sorted(matches)[0]
            logging.warning(
                "Ambiguous embed '%s': %d files share that name; using %s",
                target, len(matches), chosen,
            )
            return chosen
    return None


# ---- OCRmyPDF ----
def ocr_pdf_local(pdf_path: Path, in_place: bool) -> Optional[str]:
    """
    Run OCRmyPDF with --skip-text. If `in_place` is False, writes to a
    temp file and cleans it up. Returns extracted text, or None on hard
    failure.
    """
    output_path: Optional[Path] = None
    cleanup = False
    try:
        if in_place:
            output_path = pdf_path
        else:
            tmp = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
            tmp.close()
            output_path = Path(tmp.name)
            cleanup = True

        try:
            # Pass positionally to be robust across OCRmyPDF versions —
            # 17.x renamed `input_file` to `input_file_or_options`.
            ocrmypdf.ocr(
                str(pdf_path),
                str(output_path),
                skip_text=True,         # skip pages that already have text
                deskew=True,
                progress_bar=False,
                jobs=4,
            )
        except ocrmypdf.exceptions.PriorOcrFoundError:
            # PDF already has a text layer — fine, just read the original
            output_path = pdf_path
            cleanup = False
        except ocrmypdf.exceptions.DigitalSignatureError:
            logging.warning("PDF has a digital signature, can't add OCR layer: %s", pdf_path.name)
            output_path = pdf_path
            cleanup = False
        except ocrmypdf.exceptions.EncryptedPdfError:
            logging.warning("PDF is encrypted: %s", pdf_path.name)
            return None

        return extract_pdf_text(output_path)
    except Exception as e:
        logging.warning("OCRmyPDF failed on %s: %s", pdf_path.name, e)
        return None
    finally:
        if cleanup and output_path and output_path.exists() and output_path != pdf_path:
            try:
                output_path.unlink()
            except OSError:
                pass


def extract_pdf_text(pdf_path: Path) -> str:
    try:
        reader = pypdf.PdfReader(str(pdf_path))
        return "\n\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception as e:
        logging.warning("Text extraction failed on %s: %s", pdf_path.name, e)
        return ""


def get_pdf_page_count(pdf_path: Path) -> int:
    try:
        return len(pypdf.PdfReader(str(pdf_path)).pages)
    except Exception:
        return 1


# ---- Mistral OCR ----
class MistralOCR:
    def __init__(self, api_key: str):
        self.client = Mistral(api_key=api_key)

    def ocr_pdf(self, pdf_path: Path) -> Optional[str]:
        try:
            with open(pdf_path, "rb") as f:
                content = f.read()
            uploaded = self.client.files.upload(
                file={"file_name": pdf_path.name, "content": content},
                purpose="ocr",
            )
            signed = self.client.files.get_signed_url(file_id=uploaded.id)
            response = self.client.ocr.process(
                model="mistral-ocr-latest",
                document={"type": "document_url", "document_url": signed.url},
            )
            return "\n\n".join(p.markdown for p in response.pages)
        except Exception as e:
            logging.warning("Mistral OCR failed on %s: %s", pdf_path.name, e)
            return None

    def ocr_image(self, img_path: Path) -> Optional[str]:
        try:
            with open(img_path, "rb") as f:
                data = f.read()
            mime = {
                ".png": "image/png",
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".gif": "image/gif",
                ".webp": "image/webp",
                ".tiff": "image/tiff",
                ".tif": "image/tiff",
                ".bmp": "image/bmp",
                ".heic": "image/heic",
            }.get(img_path.suffix.lower(), "application/octet-stream")
            b64 = base64.b64encode(data).decode("ascii")
            response = self.client.ocr.process(
                model="mistral-ocr-latest",
                document={"type": "image_url", "image_url": f"data:{mime};base64,{b64}"},
            )
            return "\n\n".join(p.markdown for p in response.pages)
        except Exception as e:
            logging.warning("Mistral image OCR failed on %s: %s", img_path.name, e)
            return None


# ---- Block building / inserting ----
def build_ocr_block(attachment_name: str, ocr_text: str) -> str:
    """Build an Obsidian foldable callout containing the OCR text.

    Format:
        > [!note]- OCR text: <filename>
        > line 1 of transcription
        > line 2 of transcription
        > ...

    The `[!note]-` (note the trailing '-') makes it collapsed by default.
    Every content line is prefixed with '> ' so it stays inside the callout.
    This renders reliably in both reading and live-preview modes, unlike a
    raw <details> block with HTML inside, and preserves Mistral's line
    breaks so handwritten notes keep their structure. HTML entities that
    Mistral emits (&amp; &lt; &gt; &#39; &quot;) are unescaped back to plain
    characters so the text reads naturally.

    Blank lines in the source are kept as '>' (an empty callout line) so
    paragraph breaks survive without breaking out of the callout.
    """
    import html

    if not ocr_text.strip():
        ocr_text = "(no text extracted)"
    ocr_text = html.unescape(ocr_text)

    lines = []
    for raw in ocr_text.splitlines():
        line = raw.rstrip()
        lines.append(f"> {line}" if line else ">")

    header = f"{CALLOUT_MARKER_PREFIX} {attachment_name}"
    return header + "\n" + "\n".join(lines)


def insert_ocr_block(md_lines: list[str], after_line_idx: int, block: str) -> list[str]:
    new_lines = md_lines[: after_line_idx + 1]
    new_lines.append("")  # blank line before the callout
    new_lines.extend(block.splitlines())
    new_lines.append("")  # blank line AFTER: terminates the callout so a
                          # following ![[image]] is not swallowed into it
    new_lines.extend(md_lines[after_line_idx + 1 :])
    return new_lines


# ---- Per-attachment OCR dispatch ----
def ocr_attachment(
    attachment: Path,
    mistral: Optional[MistralOCR],
    in_place_pdf_modify: bool,
    force_mistral: bool,
) -> Optional[str]:
    suffix = attachment.suffix.lower()

    if suffix in PDF_EXTS:
        if force_mistral:
            if mistral is None:
                logging.error("--force-mistral set but no Mistral key. Skipping %s.", attachment.name)
                return None
            return mistral.ocr_pdf(attachment)

        text = ocr_pdf_local(attachment, in_place=in_place_pdf_modify) or ""
        pages = max(1, get_pdf_page_count(attachment))
        chars_per_page = len(text) / pages

        if chars_per_page < MIN_CHARS_PER_PAGE:
            if mistral is None:
                logging.warning(
                    "Low yield on %s (%.0f chars/page) and no Mistral key — keeping local result.",
                    attachment.name, chars_per_page,
                )
                return text or None
            logging.info(
                "Low yield on %s (%.0f chars/page) — falling back to Mistral",
                attachment.name, chars_per_page,
            )
            mistral_text = mistral.ocr_pdf(attachment)
            return mistral_text or (text or None)
        return text

    if suffix in IMAGE_EXTS:
        if mistral is None:
            logging.warning("Image OCR needs Mistral; skipping %s", attachment.name)
            return None
        return mistral.ocr_image(attachment)

    return None


# ---- Per-note processing ----
def process_note(
    md_path: Path,
    vault: Path,
    output_path: Path,
    mistral: Optional[MistralOCR],
    in_place_pdf_modify: bool,
    force_mistral: bool,
    convert_links: bool,
    attachment_index: Optional[dict[str, list[Path]]] = None,
    mirror_attachments_to: Optional[Path] = None,
) -> dict:
    stats = {
        "links_converted": 0,
        "embeds": 0,
        "ocr_done": 0,
        "skipped_existing": 0,
        "skipped_remote": 0,
        "errors": 0,
        "attachments_mirrored": 0,
    }

    md_text = md_path.read_text(encoding="utf-8")
    modified = False

    # Step 1: convert plain links to embeds, if enabled.
    if convert_links:
        new_text, n_converted = convert_links_to_embeds(md_text)
        if n_converted > 0:
            logging.info("[%s] converted %d link(s) to embeds", md_path.name, n_converted)
            md_text = new_text
            stats["links_converted"] = n_converted
            modified = True

    md_lines = md_text.splitlines()
    embeds = find_embeds(md_text)
    if not embeds:
        if modified or output_path != md_path:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
        return stats

    stats["embeds"] = len(embeds)

    # Step 2: OCR each embed (bottom-up so line indices stay valid as we insert).
    for alt, embed_path, line_idx in reversed(embeds):
        attachment = resolve_attachment(md_path, embed_path, vault, attachment_index)
        if attachment is REMOTE_EMBED:
            logging.debug("[%s] skipping remote embed %s", md_path.name, embed_path)
            stats["skipped_remote"] += 1
            continue
        if attachment is None:
            logging.warning("[%s] cannot resolve %s", md_path.name, embed_path)
            stats["errors"] += 1
            continue
        # Past this point it's a real Path on disk.
        attachment: Path = attachment  # type: ignore[assignment]
        if attachment.suffix.lower() not in SUPPORTED_EXTS:
            continue

        # If we're in test mode (mirror_attachments_to set), copy the attachment
        # into the test output preserving the vault layout, so embeds preview
        # correctly when the test_output folder is opened as a vault.
        if mirror_attachments_to is not None:
            try:
                rel_to_vault = attachment.relative_to(vault)
                dest = mirror_attachments_to / rel_to_vault
                if not dest.exists():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(attachment, dest)
                    stats["attachments_mirrored"] += 1
            except ValueError:
                logging.warning(
                    "[%s] attachment %s is outside the vault, can't mirror to test output",
                    md_path.name, attachment,
                )
            except OSError as e:
                logging.warning("[%s] could not mirror %s: %s", md_path.name, attachment.name, e)

        if has_existing_ocr_block(md_lines, line_idx, attachment.name):
            logging.debug("[%s] OCR block already present for %s", md_path.name, attachment.name)
            stats["skipped_existing"] += 1
            continue

        logging.info("[%s] OCR %s", md_path.name, attachment.name)
        try:
            text = ocr_attachment(
                attachment, mistral,
                in_place_pdf_modify=in_place_pdf_modify,
                force_mistral=force_mistral,
            )
        except Exception as e:
            logging.error("[%s] OCR error on %s: %s", md_path.name, attachment.name, e)
            stats["errors"] += 1
            continue

        if not text:
            logging.warning("[%s] no text from %s", md_path.name, attachment.name)
            stats["errors"] += 1
            continue

        block = build_ocr_block(attachment.name, text)
        md_lines = insert_ocr_block(md_lines, line_idx, block)
        modified = True
        stats["ocr_done"] += 1

    # Always write to output_path in test mode (so test output is complete);
    # in production, only write if we changed something.
    if modified or output_path != md_path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    return stats


# ---- Main ----
def main() -> int:
    parser = argparse.ArgumentParser(
        description="OCR PDF/image embeds in an Obsidian vault and inline the text as callouts.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--vault", type=Path, required=True, help="Path to Obsidian vault root")
    parser.add_argument(
        "--mistral-api-key",
        type=str,
        default=os.environ.get("MISTRAL_API_KEY"),
        help="Mistral API key (or set the MISTRAL_API_KEY env var)",
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help=f"Test mode: process first {TEST_NOTE_LIMIT} notes with embeds, write modified .md "
             "files to an 'ocr_test_output' folder inside the vault, do not modify the vault or PDFs.",
    )
    parser.add_argument(
        "--test-output",
        type=Path,
        default=None,
        help="Override the test-mode output folder (default: <vault>/ocr_test_output)",
    )
    parser.add_argument(
        "--force-mistral",
        action="store_true",
        help="Skip OCRmyPDF and send all PDFs straight to Mistral (better for handwriting batches)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Process at most N notes (any mode). Useful for resumable runs.",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="FOLDER_NAME",
        help="Skip any folder with this name (and everything inside it). Matches "
             "the folder name only, so it applies wherever that name appears in "
             "the vault. Can be passed multiple times: "
             "--exclude '6. Work' --exclude 'Archive'.",
    )
    parser.add_argument(
        "--only",
        type=str,
        default=None,
        metavar="SUBSTRING",
        help="Only process notes whose vault-relative path contains this "
             "substring (case-insensitive). Applied BEFORE --test/--limit "
             "truncation, so e.g. --test --only reMarkable previews the "
             "first few recovered-handwriting notes specifically.",
    )
    parser.add_argument(
        "--no-convert-links",
        action="store_true",
        help="Don't convert plain Markdown links to embeds. By default, the script "
             "rewrites [foo.pdf](path) into ![foo.pdf](path) so the PDF previews "
             "in Obsidian and OCR Extractor / this script can find it.",
    )
    parser.add_argument("-v", "--verbose", action="store_true")

    args = parser.parse_args()
    setup_logging(args.verbose)

    vault: Path = args.vault.resolve()
    if not vault.is_dir():
        logging.error("Vault path is not a directory: %s", vault)
        return 2

    mistral: Optional[MistralOCR] = None
    if args.mistral_api_key:
        mistral = MistralOCR(args.mistral_api_key)
    else:
        logging.warning("No Mistral API key found. Image OCR and handwriting fallback are disabled.")

    test_mode = args.test
    if test_mode:
        test_output = (args.test_output or (vault / "ocr_test_output")).resolve()
        test_output.mkdir(parents=True, exist_ok=True)
        logging.info("TEST MODE — output: %s (vault and PDFs untouched)", test_output)
        in_place_pdf_modify = False
    else:
        test_output = None
        in_place_pdf_modify = True

    convert_links = not args.no_convert_links
    exclude_names = set(args.exclude)
    if exclude_names:
        logging.info("Excluding folder name(s): %s", ", ".join(sorted(exclude_names)))

    # Find candidates: .md files with either supported embeds OR (if conversion
    # is enabled) supported plain links. With 99% of notes still using plain
    # links from an ENEX export, we want both kinds picked up.
    all_md = find_markdown_files(vault)

    # Apply --exclude filter: drop any note whose path contains an excluded
    # folder name as one of its components.
    if exclude_names:
        before = len(all_md)
        all_md = [
            md for md in all_md
            if not any(part in exclude_names for part in md.relative_to(vault).parts[:-1])
        ]
        logging.info("Excluded %d notes (%d remaining)", before - len(all_md), len(all_md))

    # Build the vault-wide attachment index ONCE (basename -> [paths]).
    # This is what lets us resolve bare ![[IMG-1234.pdf]] wikilinks.
    logging.info("Indexing attachments under %s ...", vault)
    attachment_index = build_attachment_index(vault)
    logging.info(
        "Indexed %d attachment file(s) (%d distinct names)",
        sum(len(v) for v in attachment_index.values()), len(attachment_index),
    )

    candidates: list[Path] = []
    for md in all_md:
        try:
            text = md.read_text(encoding="utf-8")
        except Exception as e:
            logging.warning("Could not read %s: %s", md, e)
            continue
        if find_embeds(text):
            candidates.append(md)
            continue
        if convert_links and (
            LINK_TO_EMBED_PATTERN.search(text)
            or WIKILINK_TO_EMBED_PATTERN.search(text)
        ):
            candidates.append(md)

    logging.info(
        "%d candidate notes (with embeds or convertible links) out of %d eligible .md files",
        len(candidates), len(all_md),
    )

    if args.only:
        needle = args.only.casefold()
        before = len(candidates)
        candidates = [
            md for md in candidates
            if needle in str(md.relative_to(vault)).casefold()
        ]
        logging.info(
            "--only %r: %d of %d candidates match",
            args.only, len(candidates), before,
        )
        if not candidates:
            logging.warning(
                "No candidate notes match --only %r. Nothing to do. "
                "Check the substring against the paths in unresolved_embeds.csv.",
                args.only,
            )

    if test_mode:
        candidates = candidates[:TEST_NOTE_LIMIT]
        logging.info("Test mode: processing %d notes", len(candidates))
    elif args.limit is not None:
        candidates = candidates[: args.limit]
        logging.info("Limit set: processing %d notes", len(candidates))

    totals = {
        "links_converted": 0,
        "embeds": 0,
        "ocr_done": 0,
        "skipped_existing": 0,
        "skipped_remote": 0,
        "errors": 0,
        "attachments_mirrored": 0,
    }
    for i, md in enumerate(candidates, 1):
        rel = md.relative_to(vault)
        logging.info("(%d/%d) %s", i, len(candidates), rel)
        if test_mode:
            assert test_output is not None
            output_path = test_output / rel
        else:
            output_path = md

        try:
            stats = process_note(
                md, vault, output_path, mistral,
                in_place_pdf_modify=in_place_pdf_modify,
                force_mistral=args.force_mistral,
                convert_links=convert_links,
                attachment_index=attachment_index,
                mirror_attachments_to=test_output if test_mode else None,
            )
            for k, v in stats.items():
                totals[k] += v
        except Exception:
            logging.exception("Failed to process %s", md)
            totals["errors"] += 1

    print()
    print("=" * 60)
    print("Summary")
    print("=" * 60)
    print(f"Notes processed:      {len(candidates)}")
    print(f"Links -> embeds:      {totals['links_converted']}")
    print(f"Embeds found:         {totals['embeds']}")
    print(f"OCR completed:        {totals['ocr_done']}")
    print(f"Already had OCR:      {totals['skipped_existing']}")
    print(f"Skipped (remote URL): {totals['skipped_remote']}")
    if test_mode:
        print(f"Attachments mirrored: {totals['attachments_mirrored']}")
    print(f"Errors (unresolved):  {totals['errors']}")
    if test_mode and test_output is not None:
        print(f"\nTest output written to: {test_output}")
        print("Open a few of those modified .md files in a text editor or in")
        print("a separate Obsidian vault to verify before running for real.")
    return 0


if __name__ == "__main__":
    sys.exit(main())