# ENEX_TO_OBSIDIAN(1)

## NAME

**enex_to_obsidian** — Convert Evernote ENEX exports into an Obsidian vault.

## SYNOPSIS

```
python enex_to_obsidian.py [INPUT_DIR] [OUTPUT_DIR]
                           [--link-style markdown|wikilink]
                           [--no-frontmatter]
```

## DESCRIPTION

Converts every `.enex` file in *INPUT_DIR* into a folder of Markdown notes under *OUTPUT_DIR*. Each ENEX becomes a subfolder named after the notebook; each note becomes a `.md` file with YAML frontmatter (title, created, updated, author, source-url, tags). All embedded resources (images, PDFs, attachments) are deduplicated by content MD5 and written once to a single top-level `_resources/` folder using the filename scheme `<12-hex-md5>_<original-name>.<ext>`. `<en-media>` references in note bodies are replaced with embed links pointing into `_resources/`.

The converter uses streaming `lxml.iterparse`, so very large ENEX files (hundreds of MB) are processed without loading the whole file into memory.

Cross-platform: works on macOS, Linux and Windows.

## OPTIONS

**INPUT_DIR**
: Directory containing one or more `.enex` files. Subdirectories are not searched. Defaults to `./Evernote_Exports`.

**OUTPUT_DIR**
: Output directory. Created if it does not exist. Existing files with clashing names are not overwritten; a numeric suffix is appended. Defaults to `./Obsidian_Vault`.

**--link-style wikilink**
: Embeds rendered as `![[filename.ext]]`. Obsidian shows them inline (images and PDFs render in the preview). This is the form the companion script `ocr_vault.py` expects. **RECOMMENDED.**

**--link-style markdown**
: Embeds rendered as `![](../_resources/filename.ext)`. Standard Markdown but not inline-viewable in Obsidian the same way, and downstream tooling in this project does **not** support it. Default is `markdown` — pass `wikilink` explicitly.

**--no-frontmatter**
: Omit the YAML frontmatter block at the top of each note. Default is to include it (with title, created, updated, tags, source, author).

## OUTPUT LAYOUT

```
OUTPUT_DIR/
    _resources/
        <hash>_attachment1.png
        <hash>_attachment2.pdf
        ...
    Notebook A/
        Note Title 1.md
        Note Title 2.md
    Notebook B/
        ...
```

## REQUIREMENTS

Python 3.10+, and:

```
pip install markdownify beautifulsoup4 lxml
```

No external system dependencies beyond Python.

## EXAMPLES

Convert all ENEX in a folder, Obsidian-style embeds:

```bash
# macOS / Linux
python3 enex_to_obsidian.py ~/EvernoteBackup ~/Vaults/Notes \
                            --link-style wikilink
```

```powershell
# Windows PowerShell
python enex_to_obsidian.py "C:\Evernote_Work\Evernote_Exports" `
                           "C:\Vaults\Obsidian" `
                           --link-style wikilink
```

Verify the result after conversion:

```bash
# macOS / Linux
find OUTPUT_DIR -name "*.md" | wc -l               # notes
ls OUTPUT_DIR/_resources | wc -l                   # assets
```

```powershell
# Windows PowerShell
(Get-ChildItem OUTPUT_DIR -Recurse -Filter *.md).Count
(Get-ChildItem OUTPUT_DIR\_resources).Count
```

## VERIFICATION

After a run, the count of `<note>` elements in the source ENEX should exactly match the number of `.md` files produced. The "unique asset" count printed at the end should match the number of distinct resources across all ENEX (typically far fewer than the raw resource count, because duplicate images across notes are deduplicated).

## KNOWN LIMITATIONS

- URL-encoded filenames in source notes (e.g. `%20` for space) are not decoded; a small number of embeds with exotic characters in original filenames may remain unresolved post-conversion. In practice this is fewer than 10 per thousand notes and is cosmetic.
- The `markdown` link style works but is not compatible with the companion `ocr_vault.py` tooling.

## SEE ALSO

`ocr_vault(1)`

## AUTHOR

Stuart Mingay; pipeline verification assisted by Claude.
