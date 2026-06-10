# Tags Sidecar JSON Metadata Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Replace CSV-centric tag output with one `.tags.json` file per movie plus a regenerated global `subtitle_tags.jsonl` index, while removing `confidence`, `evidence_ja`, and raw subtitle text from metadata outputs.

**Architecture:** Each source SRT gets a sidecar JSON under `/Volumes/Expansion 1/translated srts/metadata/<source-relative-dir>/<filename>.tags.json`. The sidecar JSON is the source of truth. The global JSONL index is rebuilt or updated from sidecar JSON records for fast search/import, and CSV output is removed.

**Tech Stack:** Python CLI, existing `translate_srts.py`, `unittest`, JSON schema constrained Codex tag extraction.

---

## Target Metadata Shape

For source:

`/Volumes/Expansion 1/to_be_uploaded_srts/movies-6/hoks-192.srt`

Write sidecar:

`/Volumes/Expansion 1/translated srts/metadata/movies-6/hoks-192.tags.json`

Expected JSON shape:

```json
{
  "filename": "hoks-192.srt",
  "paths": {
    "source": "/Volumes/Expansion 1/to_be_uploaded_srts/movies-6/hoks-192.srt",
    "zh_srt": "/Volumes/Expansion 1/translated srts/zh-CN/movies-6/hoks-192.srt",
    "en_srt": "/Volumes/Expansion 1/translated srts/en/movies-6/hoks-192.srt"
  },
  "tags": {
    "zh": ["早安问候", "非语言发声", "呼吸声"],
    "en": ["morning greeting", "nonverbal vocalization", "breathing sounds"]
  },
  "facets": {
    "setting": [],
    "roles": [],
    "relationship": [],
    "body_traits": [],
    "outfit": [],
    "scenario": [],
    "mood_style": ["轻松"],
    "audio_style": ["喘息多"],
    "dialogue_density": "low"
  },
  "quality": {
    "tag_quality": "low_information",
    "warnings": []
  },
  "safety": {
    "blocked_minor_coded_terms": false
  }
}
```

Do not output:

- `confidence`
- `evidence_ja`
- sampled subtitle text
- raw Japanese evidence
- CSV files

## Task 1: Update Tag Schema

Status: Completed. Updated `codex_tags.schema.json` and `build_tag_record()` to produce nested `tags`, `facets`, `quality`, and `safety` metadata without `confidence` or `evidence_ja`; verified with `python3 -m unittest tests.test_translate_srts.TagExtractionTests -v`.

**Files:**
- Modify: `codex_tags.schema.json`
- Modify: `tests/test_translate_srts.py`

**Step 1: Write failing schema/record test**

Add a test expecting `build_tag_record()` to return the nested shape:

```python
record = translate_srts.build_tag_record(...)
assert "confidence" not in record
assert "evidence_ja" not in record
assert record["tags"]["zh"] == ["护士"]
assert record["facets"]["outfit"] == ["护士服"]
assert record["quality"]["tag_quality"] == "good"
```

Run:

`python3 -m unittest tests.test_translate_srts.TagExtractionTests -v`

Expected: fail because the current record is flat and still accepts old fields.

**Step 2: Modify schema**

Change `codex_tags.schema.json` to request:

- `tags_zh`
- `tags_en`
- `setting`
- `roles`
- `relationship`
- `body_traits`
- `outfit`
- `scenario`
- `mood_style`
- `audio_style`
- `dialogue_density`
- `tag_quality`
- `warnings`
- `blocked_minor_coded_terms`

Remove:

- `confidence`
- `evidence_ja`

**Step 3: Run schema-related tests**

Run:

`python3 -m unittest tests.test_translate_srts.TagExtractionTests -v`

Expected: pass after implementation.

## Task 2: Implement Sidecar JSON Output

Status: Completed. Added `tag_sidecar_path_for()` and `write_tag_sidecar()`; verified sidecar path and atomic JSON write behavior with `python3 -m unittest tests.test_translate_srts.TagExtractionTests -v`.

**Files:**
- Modify: `translate_srts.py`
- Modify: `tests/test_translate_srts.py`

**Step 1: Write failing tests**

Add tests for:

```python
path = translate_srts.tag_sidecar_path_for(source_file, source_root, output_root)
assert path == output_root / "metadata" / "movies-6" / "hoks-192.tags.json"
```

and:

```python
sidecar_path = translate_srts.write_tag_sidecar(output_root, source_root, source_file, record)
assert sidecar_path.exists()
assert json.loads(sidecar_path.read_text()) == record
```

Run:

`python3 -m unittest tests.test_translate_srts.TagExtractionTests -v`

Expected: fail because these helpers do not exist.

**Step 2: Implement helpers**

Add:

- `tag_sidecar_path_for(source_file, source_root, output_root) -> Path`
- `write_tag_sidecar(output_root, source_root, source_file, record) -> Path`

Rules:

- Preserve source relative directory under `metadata/`.
- Use original stem plus `.tags.json`.
- Write UTF-8 pretty JSON with `ensure_ascii=False`.
- Write via temporary file then atomic rename.

## Task 3: Replace CSV With JSONL Index

Status: Completed. Replaced metadata index writing with sidecar-backed `subtitle_tags.jsonl` generation and no CSV creation; verified with `python3 -m unittest discover -s tests -v`.

**Files:**
- Modify: `translate_srts.py`
- Modify: `tests/test_translate_srts.py`

**Step 1: Write failing test**

Expect no CSV path/output from metadata writing. Expect JSONL to contain flattened sidecar records, one line per sidecar:

```python
jsonl_path = translate_srts.write_tag_index_from_sidecars(output_root)
assert jsonl_path == output_root / "metadata" / "subtitle_tags.jsonl"
assert not (output_root / "metadata" / "subtitle_tags.csv").exists()
```

**Step 2: Implement JSONL index generation**

Replace `write_tag_indexes()` behavior with:

- Write sidecar JSON for each new/updated record.
- Rebuild `metadata/subtitle_tags.jsonl` by scanning `metadata/**/*.tags.json`.
- Do not write `subtitle_tags.csv`.
- If an old CSV exists from previous runs, leave it untouched unless user explicitly asks cleanup; do not delete files implicitly.

**Step 3: Update CLI print output**

When tags are written, print:

- `wrote-tag-sidecar <path>`
- `wrote-tag-index <path>`

Do not print `wrote-tags <csv>`.

## Task 4: Update Tag Prompt and Safety Filtering

Status: Completed. Updated prompt constraints and expanded tests to verify no `confidence`, `evidence_ja`, raw subtitle lines, Japanese source-word tags, or sexualized minor-coded tags are requested; safety filtering now covers all list-valued tag/facet fields. Verified with `python3 -m unittest discover -s tests -v` and `python3 -m py_compile translate_srts.py tests/test_translate_srts.py`.

**Files:**
- Modify: `translate_srts.py`
- Modify: `tests/test_translate_srts.py`

**Step 1: Update prompt**

Revise `build_tag_prompt()` to tell Codex:

- Output only search metadata.
- Do not output `confidence`.
- Do not output `evidence_ja`.
- Do not include raw subtitle lines.
- Tags must be Chinese/English, not Japanese source words.

**Step 2: Update filtering**

Apply minor-coded filtering to:

- `tags.zh`
- `tags.en`
- `facets.roles`
- `facets.outfit`
- `facets.scenario`
- other list-valued facet fields where unsafe terms could appear

If filtering removes any term:

- Set `safety.blocked_minor_coded_terms = true`.
- Append `minor_coded_terms_removed` to `quality.warnings`.

**Step 3: Run tests**

Run:

`python3 -m unittest discover -s tests -v`

Expected: pass.

## Task 5: Re-run Real Sample

Status: Completed. Forced real-sample rerun succeeded with `python3 translate_srts.py --file '/Volumes/Expansion 1/to_be_uploaded_srts/movies-6/hoks-192.srt' --targets zh-CN,en --extract-tags --batch-size 50 --timeout 900 --force`; wrote cleaned 9-cue zh-CN/en SRT outputs, sidecar JSON `/Volumes/Expansion 1/translated srts/metadata/movies-6/hoks-192.tags.json`, and rebuilt `/Volumes/Expansion 1/translated srts/metadata/subtitle_tags.jsonl`. Verified metadata contains no `confidence`, `evidence_ja`, raw Japanese evidence, or sampled subtitle text with `rg`; existing legacy CSV was left untouched.

**Files:**
- Modify: `docs/plans/2026-05-17-subtitle-translation-and-tagging.md`
- Modify: this plan file

**Step 1: Compile and test**

Run:

```bash
python3 -m unittest discover -s tests -v
python3 -m py_compile translate_srts.py tests/test_translate_srts.py
```

Expected: all pass.

**Step 2: Force re-run sample**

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

- SRT outputs remain cleaned.
- Sidecar JSON is written to:
  `/Volumes/Expansion 1/translated srts/metadata/movies-6/hoks-192.tags.json`
- Global JSONL index is written to:
  `/Volumes/Expansion 1/translated srts/metadata/subtitle_tags.jsonl`
- No new CSV output is produced.
- Sidecar JSON contains no `confidence`, no `evidence_ja`, and no raw subtitle text.

**Step 3: Update checklists**

Mark this plan complete and mark the corresponding item in:

`docs/plans/2026-05-17-subtitle-translation-and-tagging.md`
