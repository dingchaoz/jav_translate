# Parallel Workers Benchmark Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Add safe file-level parallel workers to the subtitle translator, then run a small real end-to-end benchmark to verify whether `--workers 2/3` improves throughput by roughly 1.7x-2.5x.

**Architecture:** Keep one main process that owns file discovery and progress reporting. Use a bounded `ThreadPoolExecutor` to process different SRT files concurrently; each file still translates its own batches sequentially. Writes remain path-isolated per source file, while SQLite job status and metadata index rebuilds are protected with locks.

**Tech Stack:** Python `concurrent.futures.ThreadPoolExecutor`, SQLite WAL/busy timeout, existing Codex/Kimi provider router, existing SRT parser/rebuilder, `unittest`, temporary output roots under project `tmp/`.

---

## Implementation Status

- [x] Add `--file-list` support and source-root safety validation. Verified with `python3 -m unittest tests.test_translate_srts.ProviderConfigTests tests.test_translate_srts.ProcessingTests -v`.
- [x] Make `JobStore` thread-safe and serialize metadata JSONL rebuilds. Verified with full unit tests.
- [x] Add `--workers` file-level parallelism with worker progress labels. Verified with mocked two-file worker test and dry-run file-list test.
- [x] Add `--metrics-json` runtime output. Verified with unit test and `tmp/parallel_benchmark/dry-run.metrics.json`.
- [x] Create fixed benchmark file list at `tmp/parallel_benchmark/files.txt` and validate it with dry-run.
- [x] Run real sequential/workers benchmark. Completed on 2026-05-17 with `tmp/parallel_benchmark/files.txt`: workers=1 took 495.521s, workers=2 took 304.798s (1.63x), workers=3 took 198.732s (2.49x). All runs wrote 12 SRT files, 6 sidecar tag JSON files, and 6 JSONL records with zero retry/split/timeout log entries.

## Design Decisions

- Implement file-level concurrency only. Do not parallelize batches inside one movie in v1; batch-level concurrency would make retries, provider fallback, cue ordering, and partial writes harder to reason about.
- Add `--workers`, default `1`. Existing behavior remains unchanged unless the user opts in.
- Add `--file-list PATH` so benchmark runs use the exact same source files for sequential and parallel tests.
- Add `--metrics-json PATH` to write elapsed time, files processed, actions, provider, workers, batch size, and approximate files/hour for objective speed comparison.
- Keep `--force` required for benchmark temp output roots only. Production reruns should usually omit `--force`.
- Protect shared writes:
  - SQLite status updates use a thread-safe `JobStore`.
  - Sidecar `.tags.json` writes are path-specific and can happen in workers.
  - `metadata/subtitle_tags.jsonl` rebuild is serialized with a lock.
- Keep provider routers per worker/file call path simple. The first implementation may share immutable provider config, but each worker must avoid mutating shared provider state unsafely.

## Task 1: Add File List Input

**Files:**
- Modify: `/Users/dingchaozhang/Documents/sub_translate_codex_cli/translate_srts.py`
- Test: `/Users/dingchaozhang/Documents/sub_translate_codex_cli/tests/test_translate_srts.py`

**Step 1: Write failing tests**

Add tests for:
- `--file-list` parses as `Path`.
- file list accepts absolute paths and source-root-relative paths.
- blank lines and `# comments` are ignored.
- paths outside `source_root` raise `ValueError`.

Example expected behavior:

```python
args = parser.parse_args(["--file-list", "files.txt"])
self.assertEqual(args.file_list, Path("files.txt"))
```

**Step 2: Run tests and verify failure**

Run:

```bash
python3 -m unittest tests.test_translate_srts.ProviderConfigTests tests.test_translate_srts.ProcessingTests -v
```

Expected: failure because `--file-list` and loader do not exist.

**Step 3: Implement file list loading**

Add:
- `parser.add_argument("--file-list", type=Path, default=None, help="Process source files listed one per line.")`
- `load_file_list(file_list: Path, source_root: Path) -> list[Path]`

Rules:
- Absolute paths must be inside `source_root`.
- Relative paths are resolved against `source_root`.
- Preserve file order from the list.
- Reject missing files and non-SRT paths with clear `ValueError`.
- `--file` and `--file-list` are mutually exclusive.

**Step 4: Verify tests pass**

Run:

```bash
python3 -m unittest tests.test_translate_srts.ProviderConfigTests tests.test_translate_srts.ProcessingTests -v
```

## Task 2: Add Thread-Safe JobStore and Metadata Index Lock

**Files:**
- Modify: `/Users/dingchaozhang/Documents/sub_translate_codex_cli/translate_srts.py`
- Test: `/Users/dingchaozhang/Documents/sub_translate_codex_cli/tests/test_translate_srts.py`

**Step 1: Write failing tests**

Add tests for:
- `JobStore.set_status()` can be called from two threads without SQLite thread errors.
- `write_tag_indexes()` can be guarded by an injected lock or top-level lock during parallel runs.

**Step 2: Run tests and verify failure**

Run:

```bash
python3 -m unittest tests.test_translate_srts.ProviderRouterTests tests.test_translate_srts.TagExtractionTests -v
```

Expected: current `sqlite3` connection is not safe for worker threads.

**Step 3: Implement thread safety**

Update `JobStore`:
- open connection with `sqlite3.connect(self.path, timeout=60, check_same_thread=False)`.
- execute `PRAGMA busy_timeout=60000`.
- execute `PRAGMA journal_mode=WAL`.
- add `self.lock = threading.Lock()`.
- wrap `set_status()` and `close()` with the lock.

Add a module-level metadata index lock:

```python
METADATA_INDEX_LOCK = threading.Lock()
```

Use it around `write_tag_indexes()` calls in `run()` or in the worker wrapper.

**Step 4: Verify tests pass**

Run:

```bash
python3 -m unittest discover -s tests -v
```

## Task 3: Implement `--workers` File-Level Parallelism

**Files:**
- Modify: `/Users/dingchaozhang/Documents/sub_translate_codex_cli/translate_srts.py`
- Test: `/Users/dingchaozhang/Documents/sub_translate_codex_cli/tests/test_translate_srts.py`

**Step 1: Write failing tests**

Add tests for:
- parser default `workers == 1`.
- `--workers 0` raises an argument error or `ValueError`.
- with `workers=2`, two files are processed and both outputs are written.
- duplicate processing does not happen inside one run.
- progress logs include worker identity, such as `[worker 1]`.

**Step 2: Run tests and verify failure**

Run:

```bash
python3 -m unittest tests.test_translate_srts.ProviderConfigTests tests.test_translate_srts.ProcessingTests -v
```

Expected: failure because `--workers` and parallel run path do not exist.

**Step 3: Refactor one-file work into a worker function**

Extract the body of the current `for file_index, source_file in enumerate(files, start=1)` loop into:

```python
def process_source_file_job(
    source_file: Path,
    file_index: int,
    total_files: int,
    args: argparse.Namespace,
    source_root: Path,
    output_root: Path,
    job_store: JobStore | None,
    translate_func: Callable[..., dict[int, str]],
    translate_multi_func: Callable[..., dict[str, dict[int, str]]],
    tag_extract_func: Callable[..., dict],
    logger: Callable[[str], None],
) -> list[ProcessResult]:
    ...
```

Keep the existing sequential loop for `workers == 1`.

**Step 4: Add parallel branch for `workers > 1`**

Use:

```python
with ThreadPoolExecutor(max_workers=args.workers) as executor:
    futures = {
        executor.submit(process_source_file_job, ...): source_file
        for file_index, source_file in enumerate(files, start=1)
    }
    for future in as_completed(futures):
        future.result()
```

Rules:
- If any future fails, let the run fail after logging the source file.
- Do not submit more than one job per source file.
- Worker progress label should include file index and worker label.
- Default remains sequential for reproducibility.

**Step 5: Verify tests pass**

Run:

```bash
python3 -m unittest discover -s tests -v
python3 -m py_compile translate_srts.py tests/test_translate_srts.py
```

## Task 4: Add Runtime Metrics

**Files:**
- Modify: `/Users/dingchaozhang/Documents/sub_translate_codex_cli/translate_srts.py`
- Test: `/Users/dingchaozhang/Documents/sub_translate_codex_cli/tests/test_translate_srts.py`

**Step 1: Write failing tests**

Add a test that runs a tiny temp-source workload with `--metrics-json metrics.json` and verifies the file contains:

```json
{
  "workers": 2,
  "provider": "codex",
  "batch_size": 30,
  "total_files": 2,
  "elapsed_seconds": 1.23,
  "files_per_hour": 5853.66,
  "actions": {"written": 4}
}
```

Exact timing values should not be asserted; assert keys and positive values.

**Step 2: Run test and verify failure**

Run:

```bash
python3 -m unittest tests.test_translate_srts.ProcessingTests -v
```

Expected: failure because metrics output does not exist.

**Step 3: Implement metrics**

Add:
- `parser.add_argument("--metrics-json", type=Path, default=None)`
- `RunMetrics` dataclass or plain dict.
- `time.monotonic()` start/end around the full run.
- count result actions from all workers.

Write metrics atomically with `atomic_write_bytes()`.

**Step 4: Verify tests pass**

Run:

```bash
python3 -m unittest discover -s tests -v
```

## Task 5: Small End-to-End Benchmark

**Files:**
- No source code changes unless the benchmark reveals a bug.
- Write outputs only under `/Users/dingchaozhang/Documents/sub_translate_codex_cli/tmp/parallel_benchmark/`.

**Step 1: Build a fixed benchmark file list**

Generate a list of 6 source files with moderate cue counts so the test is real but not all-day:

```bash
python3 - <<'PY'
from pathlib import Path
import translate_srts

source_root = Path('/Volumes/Expansion 1/to_be_uploaded_srts')
selected = []
for path in sorted(source_root.rglob('*.srt')):
    if path.name.startswith('._'):
        continue
    try:
        doc = translate_srts.clean_document(translate_srts.parse_srt(path.read_bytes()))
        ja_count = len(translate_srts.collect_translatable_cues(doc))
    except Exception:
        continue
    if 80 <= ja_count <= 250:
        selected.append(path)
    if len(selected) == 6:
        break

out = Path('tmp/parallel_benchmark/files.txt')
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text('\\n'.join(str(path) for path in selected) + '\\n', encoding='utf-8')
print('\\n'.join(str(path) for path in selected))
PY
```

**Step 2: Run sequential baseline**

Use Codex only for the speed test because the user specifically wants to spend Codex quota and validate Codex concurrency:

```bash
rm -rf tmp/parallel_benchmark/sequential
time python3 translate_srts.py \
  --provider codex \
  --file-list tmp/parallel_benchmark/files.txt \
  --output-root tmp/parallel_benchmark/sequential \
  --targets zh-CN,en \
  --extract-tags \
  --batch-size 30 \
  --workers 1 \
  --force \
  --timeout 900 \
  --metrics-json tmp/parallel_benchmark/sequential.metrics.json
```

**Step 3: Run `workers=2` benchmark**

```bash
rm -rf tmp/parallel_benchmark/workers2
time python3 translate_srts.py \
  --provider codex \
  --file-list tmp/parallel_benchmark/files.txt \
  --output-root tmp/parallel_benchmark/workers2 \
  --targets zh-CN,en \
  --extract-tags \
  --batch-size 30 \
  --workers 2 \
  --force \
  --timeout 900 \
  --metrics-json tmp/parallel_benchmark/workers2.metrics.json
```

**Step 4: Run `workers=3` benchmark only if workers=2 is stable**

Run only if workers=2 completed without rate-limit loops or repeated timeouts:

```bash
rm -rf tmp/parallel_benchmark/workers3
time python3 translate_srts.py \
  --provider codex \
  --file-list tmp/parallel_benchmark/files.txt \
  --output-root tmp/parallel_benchmark/workers3 \
  --targets zh-CN,en \
  --extract-tags \
  --batch-size 30 \
  --workers 3 \
  --force \
  --timeout 900 \
  --metrics-json tmp/parallel_benchmark/workers3.metrics.json
```

**Step 5: Compare speed**

Run:

```bash
python3 - <<'PY'
import json
from pathlib import Path

base = json.loads(Path('tmp/parallel_benchmark/sequential.metrics.json').read_text())
for name in ['workers2', 'workers3']:
    path = Path(f'tmp/parallel_benchmark/{name}.metrics.json')
    if not path.exists():
        continue
    data = json.loads(path.read_text())
    speedup = base['elapsed_seconds'] / data['elapsed_seconds']
    print(name, 'elapsed=', data['elapsed_seconds'], 'speedup=', round(speedup, 2))
PY
```

Acceptance criteria:
- `workers=2` succeeds end-to-end.
- `workers=2` speedup is at least `1.5x`; target is `1.7x-2.0x`.
- `workers=3` is accepted only if it improves beyond workers=2 without repeated rate-limit/timeout failures.
- If speedup is below `1.5x`, do not recommend production parallelism yet; inspect logs for provider bottleneck, timeout retries, or file-size imbalance.

## Task 6: Production Run Recommendation

**Files:**
- No code changes.

After benchmark, choose one production command:

If workers=2 is stable and speedup is good:

```bash
python3 translate_srts.py \
  --provider codex \
  --targets zh-CN,en \
  --extract-tags \
  --batch-size 30 \
  --workers 2 \
  --timeout 900
```

If workers=3 is stable and clearly faster:

```bash
python3 translate_srts.py \
  --provider codex \
  --targets zh-CN,en \
  --extract-tags \
  --batch-size 30 \
  --workers 3 \
  --timeout 900
```

Do not use `--force` for production continuation. Existing completed files should remain skipped.

## Risks and Guardrails

- Codex CLI subprocesses can run concurrently, but service-side rate limits may reduce speedup. This is why the benchmark starts at workers=2.
- Larger worker counts can increase timeout frequency. Keep `--batch-size 30` during Codex concurrency tests.
- Multi-process runs are still not recommended. This plan implements concurrency inside one process to avoid duplicate work and metadata races.
- The benchmark writes only to project `tmp/parallel_benchmark/`, not to `/Volumes/Expansion 1/translated srts`.
- Source folder remains read-only.
