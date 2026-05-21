# OCR_VAULT(1)

## NAME

**ocr_vault** — OCR every PDF/image embed in an Obsidian vault, writing foldable readable callouts beneath each embed.

## SYNOPSIS

```
python ocr_vault.py --vault VAULT_DIR
                    [--mistral-api-key KEY]
                    [--test] [--only SUBSTR]
                    [--force-mistral] [--limit N] [-v]
```

## DESCRIPTION

Walks every `.md` file in *VAULT_DIR*, finds Obsidian-style embeds (`![[name.ext]]`) and Markdown embeds (`![alt](path.ext)`), resolves each to an attachment under `_resources/`, OCRs the file, and inserts the recognised text as a foldable callout immediately below the embed:

```
![[hash_attachment.pdf]]

> [!note]- OCR text: hash_attachment.pdf
> recognised text line 1
> recognised text line 2

```

(The trailing blank line preserves Obsidian rendering of subsequent content.)

For PDFs the script first attempts a fast local OCR via OCRmyPDF (and a `pypdf` text-layer extraction); if the result has very low yield it falls back to the Mistral cloud OCR API. For images it always uses Mistral OCR.

The script is **idempotent**: notes that already contain a `> [!note]- OCR text: <attachment>` callout are skipped on re-runs, so an interrupted job can simply be re-run.

Cross-platform: tested on macOS, Linux and Windows.

## OPTIONS

**--vault** *VAULT_DIR*
: Required. Path to the Obsidian vault root.

**--mistral-api-key** *KEY*
: Mistral API key. If omitted, the script reads the `MISTRAL_API_KEY` environment variable. One of the two must be set if any Mistral OCR call is made (always for images; for PDFs only when local OCR yields too little text).

**--test**
: Runs OCR on a small sample of candidate notes and writes the modified copies to a sibling folder `<VAULT>/ocr_test_output/` rather than mutating the live vault. The script's own scans exclude that folder, so test output never feeds back into a real run. Use this on every fresh vault before a full run.

**--only** *SUBSTR*
: Restricts processing to notes whose vault-relative path contains *SUBSTR* (case-insensitive). Useful with `--test` for targeted smoke tests, e.g. `--test --only "Daily Notebook"`.

**--force-mistral**
: Skip OCRmyPDF entirely and send every PDF straight to Mistral OCR. Best quality (especially for handwriting) but most expensive.

**--limit** *N*
: Process at most N notes in this run. Handy for incremental, resumable, or budget-capped runs.

**-v**
: Verbose logging; without it the per-note INFO lines remain but the underlying HTTP firehose from Mistral's SDK is suppressed.

## ENVIRONMENT

**MISTRAL_API_KEY**
: Used when `--mistral-api-key` is not provided.

How to set it:

```bash
# macOS / Linux (bash, zsh) — current session
export MISTRAL_API_KEY="your_key_here"

# macOS / Linux — persistent (zsh on modern macOS)
echo 'export MISTRAL_API_KEY="your_key_here"' >> ~/.zshenv
```

```powershell
# Windows PowerShell — current session only
$env:MISTRAL_API_KEY = "your_key_here"

# Windows PowerShell — persistent, user-level
[Environment]::SetEnvironmentVariable("MISTRAL_API_KEY","your_key","User")
```

## REQUIREMENTS

Python 3.10+, and:

- `mistralai` (the official SDK, v1.x or v2.x)
- `ocrmypdf`, `pypdf`, `pikepdf`
- **Tesseract OCR** and **Ghostscript** must be installed system-wide and on `PATH` for OCRmyPDF to function.

Install:

```bash
# macOS
brew install ocrmypdf
python3 -m pip install -U mistralai pypdf

# Linux (Debian/Ubuntu)
sudo apt install ocrmypdf
python3 -m pip install -U mistralai pypdf

# Windows: install Tesseract from
#   https://github.com/UB-Mannheim/tesseract/wiki
# and Ghostscript from
#   https://www.ghostscript.com/releases/
# then:
pip install ocrmypdf mistralai pypdf
```

## OUTPUT SUMMARY

At the end of each run the script prints a summary, e.g.:

```
Notes processed:      1517
Links -> embeds:      9
Embeds found:         7569
OCR completed:        4015
Already had OCR:      2300
Skipped (remote URL): 32
Errors (unresolved):  1222
```

**Errors (unresolved)** counts embeds that could not be resolved to a file. After a successful run on a Mistral-OCR'd vault this number is often inflated by Mistral's own `![img-N.jpeg]` placeholder self-references (figures inside source PDFs that were never separate files). These are cosmetic; use a separate diagnostic to confirm the composition.

## BEHAVIOUR NOTES

- **Idempotent:** re-running skips notes that already contain a callout matching `> [!note]- OCR text: <attachment>`.
- **Remote URLs skipped:** embeds whose target is an `http(s)://` URL are counted as skipped, not errors.
- **Blank-line discipline:** a blank line is inserted both before and after each callout, so a following `![[image]]` is not swallowed by the callout (Obsidian callouts have no closing delimiter and terminate only on a non-`>` line).
- **Encoding:** all reads and writes are explicitly UTF-8. Mojibake in Windows PowerShell's console output (e.g. `â†'` for an arrow) is a display artefact; verify file contents with `Get-Content -Encoding UTF8`.

## EXAMPLES

Smoke test on five Daily Notebook notes, no live writes:

```bash
# macOS / Linux
export MISTRAL_API_KEY="your_key_here"
python3 ocr_vault.py --vault "/Users/you/Obsidian/MyVault" \
                     --test --only "Daily Notebook"
```

```powershell
# Windows PowerShell
$env:MISTRAL_API_KEY = "your_key_here"
python ocr_vault.py --vault "C:\Vaults\Obsidian" `
                    --test --only "Daily Notebook"
```

Full vault OCR (the expensive one):

```bash
python3 ocr_vault.py --vault "/Users/you/Obsidian/MyVault"
```

```powershell
python ocr_vault.py --vault "C:\Vaults\Obsidian"
```

Key on the command line instead of an env var (useful in CI or one-off runs):

```bash
python3 ocr_vault.py --vault "/Users/you/Obsidian/MyVault" \
                     --mistral-api-key "your_key_here"
```

## OPERATIONAL CAUTIONS

- **Never run with Obsidian Sync active across multiple devices.** Concurrent writers (this script on one device, Sync replicating to another) cause merge duplication. Pause sync on all devices and run on exactly one machine.
- **Cost.** Mistral OCR is billed per page. The full run can be expensive on a large handwritten-heavy vault. Always smoke-test first.
- **OCRmyPDF colorspace failures.** Some PDFs containing exotic colour spaces (`/Separation`, `/DeviceCMYK`) trigger a non-fatal `NotImplementedError` from pikepdf during image optimisation. These are logged and skipped; the rest of the vault is unaffected.
- **In-place PDF rewriting.** Production mode adds a text layer to PDFs that lack one. `--skip-text` makes this idempotent, but the file is still rewritten. Back up the vault before a full run.

## SEE ALSO

`enex_to_obsidian(1)`

## AUTHOR

Stuart Mingay; OCR pipeline, debugging and bug fixes assisted by Claude.
