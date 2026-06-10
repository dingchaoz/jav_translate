# jav_translate

Local CLI for translating Japanese SRT subtitle files into Simplified Chinese and English, with optional tag sidecar extraction.

## Requirements

- Python 3.10+
- Codex CLI available as `codex` when using `--provider codex`
- Optional provider CLIs/API keys for Kimi or Anthropic modes

The default source and output paths are Mac-specific external volume paths:

- Source: `/Volumes/Expansion 1/to_be_uploaded_srts`
- Output: `/Volumes/Expansion 1/translated srts`

Pass `--source-root` and `--output-root` if another computer uses different paths.

## Usage

Run the command from the repository root:

```bash
python3 translate_srts.py \
  --targets zh-CN,en \
  --provider codex \
  --extract-tags \
  --batch-size 50 \
  --workers 3
```

Process a single file:

```bash
python3 translate_srts.py \
  --file "/Volumes/Expansion 1/to_be_uploaded_srts/movies-6/hoks-192.srt" \
  --targets zh-CN,en \
  --provider codex \
  --extract-tags
```

Dry-run first on a new machine:

```bash
python3 translate_srts.py --dry-run --limit 5 --targets zh-CN,en --extract-tags
```

## Notes

- Existing translated SRT files are skipped by default.
- Use `--force` only when intentionally overwriting existing translated outputs.
- `.env`, temporary outputs, local Codex state, caches, and SQLite run state are ignored by Git.
- Tag metadata is written under the output root's `metadata/` directory.

