# Subtitle Cleaning and Compression Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Clean low-value subtitle cues before translation, compress repeated vocalization text, and simplify tag outputs so translated SRT files are easier to read on screen.

**Architecture:** Add a preprocessing layer between SRT parsing and translation cue collection. The layer removes configured boilerplate cues, renumbers the remaining cues, normalizes repetitive vocalization text before model translation, and excludes `evidence_ja` from CSV output while retaining structured JSONL detail.

**Tech Stack:** Python CLI, existing `translate_srts.py`, `unittest`, existing Codex schema calls.

---

### Task 1: Add Cleaning Tests

Status: Completed. Verified by watching the new tests fail before implementation, then pass in `python3 -m unittest discover -s tests -v`.

**Files:**
- Modify: `tests/test_translate_srts.py`

**Step 1: Write failing tests**

Add tests that expect:

```python
def test_clean_document_removes_boilerplate_and_renumbers():
    raw = (
        "1\n00:00:01,000 --> 00:00:02,000\nご視聴ありがとうございました\n\n"
        "2\n00:00:03,000 --> 00:00:04,000\nおはよう\n\n"
    ).encode()
    document = translate_srts.clean_document(translate_srts.parse_srt(raw))
    assert [cue.number for cue in document.cues] == ["1"]
    assert document.cues[0].text == "おはよう"
```

```python
def test_compress_repeated_vocalizations():
    assert translate_srts.clean_subtitle_text("あ、あ、あ、あ、あ") == "あ、あ"
    assert translate_srts.clean_subtitle_text("ハッハッハッハッハッ") == "ハッハッ"
```

**Step 2: Run tests to verify they fail**

Run: `python3 -m unittest tests.test_translate_srts.SrtParserTests -v`

Expected: fail with missing `clean_document` / `clean_subtitle_text`.

### Task 2: Implement SRT Cleaning

Status: Completed. `clean_subtitle_text()` and `clean_document()` remove boilerplate, compress repeated vocalization text, limit consecutive duplicate vocalization cues to 2, and renumber retained cues.

**Files:**
- Modify: `translate_srts.py`
- Modify: `tests/test_translate_srts.py`

**Step 1: Implement boilerplate removal**

Add a small constant list for exact boilerplate phrases:

```python
BOILERPLATE_TEXTS = {"ご視聴ありがとうございました"}
```

Add `clean_subtitle_text(text: str) -> str | None`:

- Return `None` for boilerplate.
- Normalize whitespace.
- Compress repeated vocalization tokens.
- Keep meaningful dialogue unchanged.

**Step 2: Implement document cleaning**

Add `clean_document(document: SrtDocument) -> SrtDocument`:

- Apply `clean_subtitle_text` to each cue.
- Drop cues whose cleaned text is `None` or empty.
- Renumber remaining cues from `1`.
- Preserve original timestamps, line ending, BOM, and trailing newline behavior.

**Step 3: Wire cleaning into processing**

In `process_file`, call `clean_document(parse_srt(data))` before collecting translatable cues and before rebuilding translated output.

### Task 3: Simplify Tag Output

Status: Completed. CSV output no longer contains the `evidence_ja` column; JSONL keeps it for debug detail.

**Files:**
- Modify: `translate_srts.py`
- Modify: `tests/test_translate_srts.py`

**Step 1: Add failing test**

Expect `write_tag_indexes()` CSV output not to include the `evidence_ja` column, while JSONL still keeps the field for debug if present.

**Step 2: Implement CSV field change**

Remove `evidence_ja` from CSV fields only. Keep JSONL records unchanged.

### Task 4: Verify and Re-run Sample

Status: Completed. Re-ran `/Volumes/Expansion 1/to_be_uploaded_srts/movies-6/hoks-192.srt` with `--force`; output files now contain 9 cleaned cues.

**Files:**
- Modify: `docs/plans/2026-05-17-subtitle-translation-and-tagging.md`

**Step 1: Run tests**

Run:

```bash
python3 -m unittest discover -s tests -v
python3 -m py_compile translate_srts.py tests/test_translate_srts.py
```

Expected: all tests pass.

**Step 2: Re-run sample with overwrite**

Run:

```bash
python3 translate_srts.py \
  --file '/Volumes/Expansion 1/to_be_uploaded_srts/movies-6/hoks-192.srt' \
  --targets zh-CN,en \
  --extract-tags \
  --batch-size 50 \
  --timeout 900 \
  --force
```

Expected:

- `written zh-CN`
- `written en`
- tag CSV and JSONL updated

**Step 3: Inspect output**

Check:

- `/Volumes/Expansion 1/translated srts/zh-CN/movies-6/hoks-192.srt`
- `/Volumes/Expansion 1/translated srts/en/movies-6/hoks-192.srt`
- `/Volumes/Expansion 1/translated srts/metadata/subtitle_tags.csv`
- `/Volumes/Expansion 1/translated srts/metadata/subtitle_tags.jsonl`

Expected:

- Boilerplate cues removed.
- Cue numbers renumbered from 1.
- Repeated vocalizations shortened.
- CSV no longer includes `evidence_ja`.
