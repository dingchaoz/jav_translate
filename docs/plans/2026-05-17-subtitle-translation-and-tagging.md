# Subtitle Translation and Tagging Implementation Plan

> Agent rule: before changing code in this repository, read this plan first, choose the next unchecked task, and update this checklist when the task is completed.

**Goal:** Build a resumable local CLI that translates Japanese SRT files into Simplified Chinese and English, then extracts searchable adult-content tags from subtitle text.

**Architecture:** The source SRT folder is read-only. The CLI writes translated SRT files and metadata indexes into a separate output folder on the local Mac-mounted volume. Resume is handled by output-file existence, a job state database, and a translation cache.

**Tech Stack:** Python CLI, local `codex exec`, JSON schema constrained model outputs, CSV/JSONL metadata indexes, SQLite or JSONL state.

---

## Current Status

- [x] Created project plan file. Completed on 2026-05-17 in `docs/plans/2026-05-17-subtitle-translation-and-tagging.md`.
- [x] Created project-level Agent rules. Completed on 2026-05-17 in `AGENTS.md`.
- [x] Implement subtitle translation CLI. Completed in `translate_srts.py`; verified with unit tests, full dry-run, real sample translation, and skip-existing rerun.
- [x] Implement adult tag extraction. Completed in `translate_srts.py` with `codex_tags.schema.json`; verified with real sample extraction and tag index output.
- [x] Run full dry-run and sample real translation validation. Completed with `/tmp/sub_translate_full_dry_run.log` and sample file `movies-6/hoks-192.srt`.
- [x] Implement subtitle cleaning and repeated vocalization compression. Completed in `translate_srts.py`; verified by 14 unit tests and forced re-run of `movies-6/hoks-192.srt` producing 9 cleaned cues.
- [x] Implement sidecar JSON metadata and JSONL index. Completed in `translate_srts.py` and `codex_tags.schema.json`; verified with `python3 -m unittest discover -s tests -v`, `python3 -m py_compile translate_srts.py tests/test_translate_srts.py`, and forced real-sample rerun of `movies-6/hoks-192.srt`. Detailed plan: `docs/plans/2026-05-17-tags-sidecar-json-metadata.md`.
- [x] Implement lightweight progress logging for long batch runs. Completed in `translate_srts.py`; logs now include `[current/total]`, per-file start/done, target-language translation batch progress, tag extraction progress, and flushed output for `tail -f`. Verified with `python3 -m unittest discover -s tests -v`, `python3 -m py_compile translate_srts.py tests/test_translate_srts.py`, and `python3 translate_srts.py --dry-run --limit 2 --targets zh-CN,en --extract-tags`.
- [x] Implement Kimi-first provider fallback with Codex fallback and Kimi recheck. Completed in `translate_srts.py`; verified with mocked Kimi/Codex unit tests, `python3 -m unittest discover -s tests -v`, `python3 -m py_compile translate_srts.py tests/test_translate_srts.py`, and `python3 translate_srts.py --provider kimi-first --dry-run --limit 1 --targets zh-CN,en --extract-tags`. Real Kimi sample is blocked by current `.env` key returning `401 Invalid Authentication`. Detailed plan: `docs/plans/2026-05-17-kimi-provider-and-post-cleaning.md`.
- [x] Implement Kimi CLI provider and make it the default translation provider. Completed in `translate_srts.py`; default provider is now `kimi-cli-first` with `kimi-for-coding`, default `.env` key loading, Kimi CLI env wiring, Codex fallback, and multi-target router integration. Verified with `python3 -m unittest discover -s tests -v`, `python3 -m py_compile translate_srts.py tests/test_translate_srts.py`, `python3 translate_srts.py --dry-run --limit 2 --targets zh-CN,en --extract-tags`, and `command -v kimi` (currently no local `kimi` binary installed).
- [x] Keep malformed Kimi CLI JSON on Kimi retry/split path instead of immediately falling back to Codex. Completed in `translate_srts.py`; `ProviderResponseError` now bubbles to batch retry/split instead of marking Kimi CLI unavailable. Verified with targeted router test, full unit tests, py_compile, dry-run, and real `fpre-133.srt` temporary Kimi run where all 9 translation batches used `provider=kimi-cli`.
- [x] Compress separated numeric/token repetition in cleaned translated subtitle text. Completed in `translate_srts.py`; repeated separated tokens such as `5、5、5...` now compress to two tokens. Verified with targeted cleanup test, full unit tests, py_compile, and dry-run.
- [x] Implement file-level parallel workers and benchmark whether `--workers 2/3` improves end-to-end throughput by 1.7x-2.5x. Completed in `translate_srts.py`; verified with full unit tests, py_compile, dry-run, and real Codex benchmark where workers=3 reached 2.49x speedup with zero retry/split/timeout entries. Detailed plan: `docs/plans/2026-05-17-parallel-workers-benchmark.md`.
- [x] Make Kimi CLI tag extraction response-format failures fall back to Codex instead of stopping long runs. Completed in `translate_srts.py`; verified with router regression tests, full unit tests, and py_compile.
- [x] Treat Kimi CLI nonzero exits that only print a resume-session hint as provider-unavailable so `kimi-cli-first` falls back to Codex. Completed in `translate_srts.py`; verified with Kimi CLI resume-only failure tests, router fallback tests, full unit tests, and py_compile.
- [x] Implement post-translation repeated subtitle cleaning for zh-CN/en outputs. Completed in `translate_srts.py`; verified by unit tests for `哈啊...`, `有了...`, and English repeated vocalizations, plus process-level output cleanup test. Detailed plan: `docs/plans/2026-05-17-kimi-provider-and-post-cleaning.md`.
- [x] Implement multi-target zh-CN/en translation, batch retry/splitting, and immediate tag sidecar writes. Completed in `translate_srts.py` with `codex_multi_translation.schema.json`; verified with `python3 -m unittest discover -s tests -v`, `python3 -m py_compile translate_srts.py tests/test_translate_srts.py`, dry-run limit 2, forced real sample `movies-6/hoks-192.srt`, and tag-only backfill for first 3 files.
- [x] Add Anthropic Claude Code provider mode for translation and tag extraction. Completed in `translate_srts.py`; added `--provider anthropic`, `--anthropic-model`, `--anthropic-tag-model`, Claude Code JSON-schema calls, and Anthropic fallback after Codex quota-like failures in Kimi-first modes. Verified with `python3 -m py_compile translate_srts.py tests/test_translate_srts.py`, `python3 -m unittest discover -s tests -v`, and Anthropic provider dry-run against project `tmp/` SRT files.
- [x] Fix Anthropic Claude Code empty stdout when `--json-schema` is used in non-interactive translation calls. Root cause was Claude Code returning successful but empty stdout when `--json-schema` invoked StructuredOutput in `claude -p`; Anthropic provider now requests plain JSON text and parses it locally, with stricter tag prompts and list coercion for tag sidecars. Verified with `python3 -m py_compile translate_srts.py tests/test_translate_srts.py`, `python3 -m unittest discover -s tests -v`, direct real Haiku translation/tag calls, a one-file real CLI run, and a two-file `--workers 2` real CLI run under `tmp/anthropic_workers2_check`.
- [x] Prepare repository for GitHub publishing to `dingchaoz/jav_translate`. Completed by adding Git ignore rules for local secrets/cache/output state and a README with clone-and-run usage; verified with `python3 -m py_compile translate_srts.py tests/test_translate_srts.py` and `python3 -m unittest discover -s tests -v`.

## Design Ideas

The tool must treat `/Volumes/Expansion 1/to_be_uploaded_srts` as a read-only input tree. It must never modify, delete, rename, or overwrite files in that source folder. All generated files go under `/Volumes/Expansion 1/translated srts` or inside this repository.

Translated subtitles are written into language-specific output trees:

- Simplified Chinese: `/Volumes/Expansion 1/translated srts/zh-CN/<source-relative-path>/<original-filename>.srt`
- English: `/Volumes/Expansion 1/translated srts/en/<source-relative-path>/<original-filename>.srt`

The original SRT filename, extension, relative directory, cue numbers, timestamps, blank-line structure, and newline style should be preserved. Only subtitle text lines are translated.

Legacy search tag output was first written as global indexes:

- `/Volumes/Expansion 1/translated srts/metadata/subtitle_tags.csv`
- `/Volumes/Expansion 1/translated srts/metadata/subtitle_tags.jsonl`

This legacy metadata design is superseded by `docs/plans/2026-05-17-tags-sidecar-json-metadata.md`: one sidecar `.tags.json` per SRT plus a regenerated global `subtitle_tags.jsonl`. New metadata must not output `confidence`, `evidence_ja`, sampled subtitle text, raw Japanese evidence, or CSV.

Tags are based on subtitle-text inference, not official movie metadata. The tag system should use controlled facets plus a small number of model-generated search tags. It must not output sexualized minor-coded tags.

Resume support uses three checkpoints:

- Final output files: if the target SRT already exists, default behavior is to skip it.
- Job state: track `pending`, `running`, `done`, `failed`, and `skipped` per `source_path + target_language`.
- Translation/tag cache: reuse previously translated cue text and previously extracted tag results.

## Preparation Work

- [x] Confirm `/Volumes/Expansion 1/to_be_uploaded_srts` is mounted before running real work. Verified by parsing sample source file and full dry-run.
- [x] Confirm `codex` is available with `codex --help`. Verified and adjusted CLI invocation to current `codex -a never exec` syntax.
- [x] Confirm output root is not equal to source root and is not inside source root. Verified by path safety tests.
- [x] Confirm `/Volumes/Expansion 1/translated srts` is writable. Verified by writing real sample SRT outputs and metadata indexes.
- [x] Run `--dry-run --limit 5` before any real translation. Completed with `python3 translate_srts.py --dry-run --limit 5 --extract-tags`.
- [x] Run a single-file real test before batch processing. Completed with sample file `/Volumes/Expansion 1/to_be_uploaded_srts/movies-6/hoks-192.srt`.

## Execution Plan

- [x] Create CLI skeleton. Completed in `translate_srts.py`; verified with `python3 translate_srts.py --dry-run --limit 1 --targets zh-CN`.
  - Add a Python entrypoint, argument parsing, default source/output paths, target language options, `--dry-run`, `--limit`, `--force`, `--resume`, `--tag-only`, and `--extract-tags`.
  - Validate source/output paths before any write.

- [x] Implement SRT parser and rebuilder. Completed in `translate_srts.py`; verified with `python3 -m unittest discover -s tests -v`.
  - Parse cue blocks into number, timestamp, subtitle text, separator, and raw line-ending style.
  - Rebuild SRT with original cue numbering, timestamps, blank lines, and filename unchanged.
  - Preserve UTF-8 BOM and trailing newline when present.

- [x] Implement Codex CLI translation call. Completed in `translate_srts.py` with schema `codex_translation.schema.json`; verified command construction with `python3 -m unittest discover -s tests -v`.
  - Use `codex exec --ephemeral --sandbox read-only --ask-for-approval never`.
  - Use a JSON schema that forces structured translations keyed by cue ID.
  - Keep target-language prompts strict: output translation only, no commentary.
  - Default to local Codex configuration, with an optional `--model` override.

- [x] Implement resume, skip, and force behavior. Completed in `translate_srts.py`; verified with unit tests and real `skip-existing` rerun.
  - Skip existing target files by default.
  - Write partial results to temporary files and atomically rename only after validation.
  - Treat stale `running` jobs as resumable on restart.
  - Allow overwrite only when `--force` is provided.

- [x] Implement adult search tag extraction. Completed in `translate_srts.py`; verified with real sample tag extraction and minor-coded tag filtering tests. Legacy flat metadata will be replaced by sidecar JSON in `docs/plans/2026-05-17-tags-sidecar-json-metadata.md`.
  - Sample representative subtitle lines from beginning, middle, end, and keyword-dense sections.
  - Use a lower-cost Codex model by default, such as `gpt-5.4-mini`, with `--tag-model` override.
  - Legacy implementation returned controlled tags, freeform tags, confidence, and Japanese evidence; this will be replaced by the sidecar JSON schema.
  - Block sexualized minor-coded tags and record `blocked_minor_coded_terms=true` when relevant.

- [x] Implement CSV and JSONL metadata output. Completed in `translate_srts.py`; verified by writing `/Volumes/Expansion 1/translated srts/metadata/subtitle_tags.csv` and `.jsonl`, with merge-by-`source_path` behavior covered by tests. This is legacy behavior and will be replaced by sidecar JSON plus JSONL index.
  - Write `subtitle_tags.csv` for spreadsheet search.
  - Write `subtitle_tags.jsonl` for structured downstream processing.
  - Legacy implementation included source path, translated paths, controlled tags, freeform tags, roles, setting, relationship, body traits, style/mood, confidence, and evidence; this will be replaced by nested `tags`, `facets`, `quality`, and `safety`.

- [x] Add tests. Completed in `tests/test_translate_srts.py`; verified with `python3 -m unittest discover -s tests -v`.
  - Cover SRT parsing/rebuild, CRLF preservation, BOM preservation, path safety, skip/force, Japanese detection, JSON schema parsing, and tag safety filtering.

- [x] Run dry-run and small-sample validation. Completed with full dry-run log `/tmp/sub_translate_full_dry_run.log` and real sample translation/extraction.
  - Run dry-run with a small limit.
  - Run one real `zh-CN` translation.
  - Run one tag extraction.
  - Confirm source folder has no writes.

## Verification Checklist

- [x] `AGENTS.md` exists at repository root. Verified with `test -f AGENTS.md`.
- [x] This plan file exists and is readable. Verified with `test -f docs/plans/2026-05-17-subtitle-translation-and-tagging.md` and `sed`.
- [x] The plan contains checklists for work status. Verified with `rg "\\[x\\]|\\[ \\]"`.
- [x] Future code changes read this plan before editing. Verified in this implementation pass by reading `AGENTS.md` and this plan before editing.
- [x] Completed tasks are marked in this file as `[x]` with a short completion note. Verified by marking the plan and Agent setup tasks above.

## Operating Notes

- Local Mac output is preferred over direct Windows output during processing. Sync to Windows after batches complete if needed.
- Use `--time-budget` or a similar option in the CLI design if long runs need scheduled pauses.
- On `Ctrl+C`, the CLI should finish or discard the current file safely, then exit without corrupting output.
- Default behavior must be safe for restarting after sleep, crash, or external drive interruption.
