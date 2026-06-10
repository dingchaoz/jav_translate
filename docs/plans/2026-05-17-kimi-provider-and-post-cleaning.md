# Kimi Provider and Post-Translation Cleaning Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Add a Kimi-first translation/tag provider with Codex fallback and automatic Kimi recheck, then add post-translation cleanup for repeated translated vocalizations and short repeated phrases.

**Architecture:** Keep the existing Codex CLI provider as a fallback, and add a small provider router that decides whether each model call should use Kimi or Codex. Kimi quota and rate-limit state are cached in memory during a run; when Kimi is unavailable, the CLI falls back to Codex, periodically rechecks Kimi, and switches back when Kimi recovers. If both Kimi and Codex are unavailable, the CLI pauses until the next Kimi recheck instead of repeatedly failing.

**Tech Stack:** Python standard library only, existing `translate_srts.py`, `unittest`, Kimi OpenAI-compatible HTTP API, existing Codex CLI integration, JSON parsing via existing `parse_codex_json_output()`.

---

## Behavior Summary

Default long-run behavior after implementation:

```bash
python3 translate_srts.py \
  --provider kimi-first \
  --kimi-model kimi-k2.5 \
  --targets zh-CN,en \
  --extract-tags \
  --batch-size 50 \
  --timeout 900
```

Provider policy:

- Try Kimi first for translation and tag extraction.
- Use Kimi model `kimi-k2.5` by default.
- Read Kimi key from `KIMI_API_KEY` first.
- Also support `--kimi-api-key-file <path>` for a local key file. Never print or log the key.
- Check Kimi balance at startup and on a configurable interval.
- If Kimi has quota/rate-limit problems, switch to Codex CLI.
- While using Codex, recheck Kimi every `--kimi-recheck-minutes 30`.
- If Kimi recovers, switch future requests back to Kimi.
- If Codex also fails with quota/rate-limit errors while Kimi is unavailable, pause until the next Kimi recheck time, then try Kimi again.
- If both providers fail with non-quota errors, fail the current job and record the error in `jobs.sqlite`.

Post-translation cleaning policy:

- Clean translated cue text after model output and before rebuilding SRT.
- Compress repeated translated vocalizations and short repeated phrases.
- Examples:
  - `哈啊，哈啊，哈啊，哈啊` -> `哈啊，哈啊`
  - `有了有了有了有了有了啊` -> `有了，有了啊`
  - `Ah, ah, ah, ah.` -> `Ah, ah.`
- If translated text becomes empty, remove that cue from the rebuilt SRT and renumber.
- Preserve source root safety: never modify `/Volumes/Expansion 1/to_be_uploaded_srts`.

## Task 1: Add Provider Options and Key Loading

Status: Completed. Added provider CLI options, Kimi key loading from `KIMI_API_KEY`, `MOONSHOT_API_KEY`, plain key files, and `.env` files; verified with `python3 -m unittest tests.test_translate_srts.ProviderConfigTests -v`.

**Files:**
- Modify: `/Users/dingchaozhang/Documents/sub_translate_codex_cli/translate_srts.py`
- Modify: `/Users/dingchaozhang/Documents/sub_translate_codex_cli/tests/test_translate_srts.py`

**Step 1: Write failing tests for argument parsing and key loading**

Add tests that verify:

```python
parser = translate_srts.build_arg_parser()
args = parser.parse_args(["--provider", "kimi-first", "--kimi-model", "kimi-k2.5"])
self.assertEqual(args.provider, "kimi-first")
self.assertEqual(args.kimi_model, "kimi-k2.5")
```

Add tests for key loading:

```python
with patch.dict(os.environ, {"KIMI_API_KEY": "env-key"}):
    self.assertEqual(translate_srts.load_kimi_api_key(None), "env-key")
```

and:

```python
key_file.write_text("file-key\n", encoding="utf-8")
self.assertEqual(translate_srts.load_kimi_api_key(key_file), "file-key")
```

Expected: fail because the options and helper do not exist yet.

**Step 2: Implement CLI options**

Add arguments:

- `--provider`, choices: `codex`, `kimi`, `kimi-first`, default `codex` for backward compatibility.
- `--kimi-model`, default `kimi-k2.5`.
- `--kimi-tag-model`, default same as `--kimi-model` unless explicitly set.
- `--kimi-base-url`, default `https://api.moonshot.ai/v1`.
- `--kimi-api-key-file`, optional `Path`.
- `--kimi-min-balance`, default `0.10`.
- `--kimi-recheck-minutes`, default `30`.
- `--both-providers-wait`, default enabled via `argparse.BooleanOptionalAction`.

**Step 3: Implement key loading**

Add:

```python
def load_kimi_api_key(path: Path | None) -> str | None:
    if os.environ.get("KIMI_API_KEY"):
        return os.environ["KIMI_API_KEY"].strip()
    if path:
        return path.expanduser().read_text(encoding="utf-8").strip()
    return None
```

Do not print key content. If provider requires Kimi and no key exists, raise a clear error:

`Kimi API key missing; set KIMI_API_KEY or pass --kimi-api-key-file`.

**Step 4: Run tests**

Run:

```bash
python3 -m unittest tests.test_translate_srts.ProviderConfigTests -v
```

Expected: pass.

## Task 2: Implement Kimi HTTP Client

Status: Completed. Added standard-library Kimi HTTP client for `/chat/completions` and `/users/me/balance`, error mapping, JSON parsing, and tests with mocked HTTP responses; verified with `python3 -m unittest tests.test_translate_srts.KimiClientTests -v`.

**Files:**
- Modify: `/Users/dingchaozhang/Documents/sub_translate_codex_cli/translate_srts.py`
- Modify: `/Users/dingchaozhang/Documents/sub_translate_codex_cli/tests/test_translate_srts.py`

**Step 1: Write failing unit tests with mocked HTTP**

Patch `urllib.request.urlopen` and verify Kimi translation sends:

- `POST /chat/completions`
- `Authorization: Bearer <key>`
- model `kimi-k2.5`
- prompt containing cue IDs and target language

Expected parsed result:

```python
{"translations": [{"id": 1, "text": "你好"}]}
```

**Step 2: Add Kimi exception types**

Add:

```python
class ProviderQuotaError(RuntimeError): ...
class ProviderRateLimitError(RuntimeError): ...
class ProviderTransientError(RuntimeError): ...
class ProviderResponseError(RuntimeError): ...
```

`ProviderRateLimitError` should carry optional `retry_after_seconds`.

**Step 3: Implement `KimiClient`**

Use Python standard library:

- `urllib.request.Request`
- `urllib.request.urlopen`
- `urllib.error.HTTPError`
- `urllib.error.URLError`

Methods:

- `chat_json(prompt: str, required_key: str, model: str, timeout: int) -> dict`
- `translate(cues, target, model, timeout) -> dict[int, str]`
- `extract_tags(source_file, sampled_lines, model, timeout) -> dict`
- `get_balance(timeout=30) -> dict`

Use request body:

```json
{
  "model": "kimi-k2.5",
  "messages": [
    {"role": "system", "content": "Return JSON only."},
    {"role": "user", "content": "..."}
  ],
  "temperature": 0.2
}
```

Parse `choices[0].message.content` using existing `parse_codex_json_output(content, required_key)`.

**Step 4: Map HTTP failures**

Map:

- HTTP `401/403`: `ProviderQuotaError` or clear auth error.
- HTTP `429`: `ProviderRateLimitError`, using `Retry-After` or `X-RateLimit-Reset` if present.
- HTTP `402` or balance-related response: `ProviderQuotaError`.
- HTTP `500/502/503/504` and URL errors: `ProviderTransientError`.
- JSON parse failure or missing fields: `ProviderResponseError`.

**Step 5: Run tests**

Run:

```bash
python3 -m unittest tests.test_translate_srts.KimiClientTests -v
```

Expected: pass.

## Task 3: Implement Provider Router and Fallback

Status: Completed. Added `ProviderRouter` for `codex`, `kimi`, and `kimi-first`; implemented Kimi balance checks, Codex fallback, Kimi recheck, provider logs, and wait-then-switch-back behavior when Codex is quota-limited; verified with `python3 -m unittest tests.test_translate_srts.ProviderRouterTests -v`.

**Files:**
- Modify: `/Users/dingchaozhang/Documents/sub_translate_codex_cli/translate_srts.py`
- Modify: `/Users/dingchaozhang/Documents/sub_translate_codex_cli/tests/test_translate_srts.py`

**Step 1: Write failing router tests**

Test cases:

1. Kimi succeeds, Codex is not called.
2. Kimi raises `ProviderRateLimitError`, Codex is called.
3. Kimi is disabled until a future recheck, Codex is used.
4. Kimi unavailable and Codex raises quota/rate-limit error, router returns a wait instruction or sleeps via injected sleeper.
5. After recheck time passes and Kimi balance is OK, router switches back to Kimi.

Use injected clock and sleeper functions so tests do not actually wait.

**Step 2: Implement provider state**

Add:

```python
@dataclass
class ProviderState:
    kimi_available: bool
    kimi_next_check_at: float
    last_kimi_balance: float | None
    last_provider: str
```

Add helper:

```python
def quota_like_error(exc: Exception) -> bool:
    text = str(exc).casefold()
    return "quota" in text or "rate limit" in text or "429" in text or "limit" in text
```

**Step 3: Implement `ProviderRouter`**

Responsibilities:

- Check Kimi balance before first Kimi use.
- Respect `kimi_min_balance`.
- Temporarily disable Kimi after quota/rate-limit.
- Fall back to Codex when Kimi unavailable.
- Periodically recheck Kimi while running on Codex.
- If Codex also has quota/rate-limit and Kimi is unavailable, sleep until Kimi recheck time when `--both-providers-wait` is enabled.

Logging examples:

```text
provider=kimi model=kimi-k2.5 balance=1.23
provider-fallback kimi->codex reason=rate_limit next_kimi_check=2026-05-17T...
provider-wait both_unavailable wait_seconds=1800 next_kimi_check=...
provider-switch codex->kimi reason=kimi_recovered balance=1.23
```

**Step 4: Integrate translation calls**

Current `process_file()` accepts `translate_func`. Keep that for tests, but pass a router-backed function from `run()` when provider is not `codex`.

Router-backed translation should have the same signature as `call_codex_translate()`:

```python
def translate(cues, target, *, model, codex_bin, timeout) -> dict[int, str]
```

**Step 5: Integrate tag extraction calls**

Current `process_tags_for_file()` calls `call_codex_extract_tags()`. Add optional `tag_extract_func` or router-backed tag extraction function.

If provider is `kimi-first`, tags should use Kimi first with `--kimi-tag-model`, then Codex fallback with `--tag-model`.

**Step 6: Run tests**

Run:

```bash
python3 -m unittest tests.test_translate_srts.ProviderRouterTests -v
python3 -m unittest discover -s tests -v
```

Expected: pass.

## Task 4: Add Post-Translation Repetition Cleanup

Status: Completed. Added `clean_translated_text()` and `apply_translations_and_clean()` so translated zh-CN/en repeated vocalizations or short repeated phrases are compressed before SRT rebuild; verified with `python3 -m unittest tests.test_translate_srts.SrtParserTests tests.test_translate_srts.ProcessingTests -v`.

**Files:**
- Modify: `/Users/dingchaozhang/Documents/sub_translate_codex_cli/translate_srts.py`
- Modify: `/Users/dingchaozhang/Documents/sub_translate_codex_cli/tests/test_translate_srts.py`

**Step 1: Write failing cleanup tests**

Add tests:

```python
self.assertEqual(clean_translated_text("哈啊，哈啊，哈啊，哈啊"), "哈啊，哈啊")
self.assertEqual(clean_translated_text("有了有了有了有了有了啊"), "有了，有了啊")
self.assertEqual(clean_translated_text("Ah, ah, ah, ah."), "Ah, ah.")
self.assertIsNone(clean_translated_text(""))
```

Add process-level test that translations returning repeated text are cleaned before output.

**Step 2: Implement `clean_translated_text()`**

Rules:

- Strip whitespace.
- Collapse excessive wave marks and punctuation.
- Compress repeated Chinese short phrases of 1-4 characters repeated 3+ times down to 2 repetitions.
- Compress repeated English vocalization tokens like `ah`, `ha`, `mm`, `oh` down to 2 repetitions.
- Keep normal dialogue intact.

Use conservative regexes so normal sentences are not damaged.

**Step 3: Clean translations before rebuild**

In `process_file()`, after all translations are collected:

```python
cleaned_translations = {}
for cue_id, text in translations.items():
    cleaned = clean_translated_text(text)
    if cleaned is not None:
        cleaned_translations[cue_id] = cleaned
```

Then rebuild with a cleaned document that can drop empty translated cues. Because cue removal changes numbering, add a helper:

```python
def apply_translations_and_clean(document, translations) -> SrtDocument
```

Then rebuild without translations.

**Step 4: Preserve validation**

The existing cue count validation currently expects translated cue count equals cleaned source cue count. Update it so validation expects the rebuilt file to parse successfully and have at least one cue when source has translatable cues. Cue count may shrink if translated text becomes empty.

**Step 5: Run tests**

Run:

```bash
python3 -m unittest tests.test_translate_srts.SrtParserTests -v
python3 -m unittest tests.test_translate_srts.ProcessingTests -v
python3 -m unittest discover -s tests -v
```

Expected: pass.

## Task 5: Progress Logs and SQLite State for Provider Decisions

Status: Completed for provider progress logs. Router logs active provider, model, fallback reason, next Kimi check, and both-provider wait events. SQLite error status continues to record the raised provider error string without storing keys or payloads. Verified with full unit tests and dry-run.

**Files:**
- Modify: `/Users/dingchaozhang/Documents/sub_translate_codex_cli/translate_srts.py`
- Modify: `/Users/dingchaozhang/Documents/sub_translate_codex_cli/tests/test_translate_srts.py`

**Step 1: Add provider log tests**

Verify logs include:

- active provider
- model
- fallback reason
- next Kimi check time
- wait message when both providers are unavailable

**Step 2: Extend job status error messages**

When a provider fails, include provider and reason in `jobs.sqlite.error`:

```text
provider=kimi error=rate_limit fallback=codex
provider=codex error=quota waiting_for=kimi
```

Do not store API keys or request payloads in SQLite.

**Step 3: Run tests**

Run:

```bash
python3 -m unittest discover -s tests -v
```

Expected: pass.

## Task 6: Kimi vs Codex Quality Test Plan

Status: Partially blocked. Code path and dry-run are verified, but the real one-file Kimi sample could not complete because the current `.env` Kimi key returns `401 Invalid Authentication` against both `https://api.moonshot.cn/v1` and `https://api.moonshot.ai/v1`. No API key value was printed. After replacing the key with a valid Moonshot/Kimi API key, rerun Step 1.

**Files:**
- Modify: `/Users/dingchaozhang/Documents/sub_translate_codex_cli/docs/plans/2026-05-17-subtitle-translation-and-tagging.md`
- Modify: `/Users/dingchaozhang/Documents/sub_translate_codex_cli/docs/plans/2026-05-17-kimi-provider-and-post-cleaning.md`

**Step 1: Run one-file Kimi sample**

Run:

```bash
python3 translate_srts.py \
  --file '/Volumes/Expansion 1/to_be_uploaded_srts/movies-6/hoks-192.srt' \
  --provider kimi \
  --kimi-model kimi-k2.5 \
  --targets zh-CN,en \
  --extract-tags \
  --force \
  --timeout 900
```

Expected:

- Kimi output files are written.
- Sidecar `.tags.json` is written.
- Logs show `provider=kimi model=kimi-k2.5`.

**Step 2: Run one-file Kimi-first fallback dry-run**

Use mocked/no-key path or a deliberately low `--kimi-min-balance` scenario in unit tests. Do not intentionally burn quota for fallback testing.

Expected:

- Kimi unavailable path falls back to Codex.
- If Codex quota-like error is simulated, router waits until Kimi recheck using injected sleeper in tests.

**Step 3: Compare FPRE repeated cue cleanup**

Force re-run a small FPRE sample after post-cleaning:

```bash
python3 translate_srts.py \
  --file '/Volumes/Expansion 1/to_be_uploaded_srts/movies-3/fpre-123.srt' \
  --provider kimi-first \
  --kimi-model kimi-k2.5 \
  --targets zh-CN,en \
  --extract-tags \
  --force \
  --timeout 900
```

Then inspect cues around the previously problematic timestamps:

```bash
python3 - <<'PY'
from pathlib import Path
import translate_srts
p=Path('/Volumes/Expansion 1/translated srts/zh-CN/movies-3/fpre-123.srt')
doc=translate_srts.parse_srt(p.read_bytes())
for cue in doc.cues:
    if cue.timing in {
        '02:05:39,180 --> 02:06:09,159',
        '02:09:20,079 --> 02:09:43,359',
    }:
        print(cue.number, cue.timing, repr(cue.text))
PY
```

Expected:

- Long repeated `哈啊...` is compressed.
- Long repeated `有了...` is compressed.
- SRT remains parseable.

**Step 4: Update plan statuses**

After implementation and verification:

- Mark Kimi-first provider fallback complete in `docs/plans/2026-05-17-subtitle-translation-and-tagging.md`.
- Mark post-translation repeated subtitle cleaning complete in `docs/plans/2026-05-17-subtitle-translation-and-tagging.md`.
- Add completion notes and verification commands to this plan.

## Open Questions for Implementation

- Confirm the exact local key file path if `KIMI_API_KEY` is not set. The implementation should support `--kimi-api-key-file` so the code does not assume a sensitive filename.
- Confirm whether full-batch production should default to `--provider kimi-first` immediately after the one-file Kimi quality sample passes.
- Decide whether to add a separate `--max-wait-minutes` safety cap for the both-providers-unavailable state. The initial implementation can wait indefinitely because the user explicitly wants long-running resume behavior.
