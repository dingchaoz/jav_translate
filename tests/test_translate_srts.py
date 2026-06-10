import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from argparse import Namespace
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import translate_srts


class FakeHTTPResponse:
    def __init__(self, payload, headers=None):
        self.payload = payload
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


class SrtParserTests(unittest.TestCase):
    def test_rebuild_preserves_crlf_bom_and_final_newline(self):
        raw = (
            b"\xef\xbb\xbf1\r\n"
            b"00:00:01,000 --> 00:00:02,000\r\n"
            + "こんにちは".encode("utf-8")
            + b"\r\n\r\n"
        )

        document = translate_srts.parse_srt(raw)
        rebuilt = translate_srts.rebuild_srt(document, {1: "你好"})

        self.assertTrue(rebuilt.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"\r\n00:00:01,000 --> 00:00:02,000\r\n", rebuilt)
        self.assertTrue(rebuilt.endswith(b"\r\n\r\n"))
        self.assertEqual(rebuilt.decode("utf-8-sig"), "1\r\n00:00:01,000 --> 00:00:02,000\r\n你好\r\n\r\n")

    def test_collect_translatable_cues_only_keeps_japanese_text(self):
        raw = (
            "1\n00:00:01,000 --> 00:00:02,000\nhello\n\n"
            "2\n00:00:03,000 --> 00:00:04,000\nありがとう\n\n"
            "3\n00:00:05,000 --> 00:00:06,000\n。\n"
        ).encode()

        document = translate_srts.parse_srt(raw)

        self.assertEqual(translate_srts.collect_translatable_cues(document), [(2, "ありがとう")])

    def test_clean_document_removes_boilerplate_and_renumbers(self):
        raw = (
            "1\n00:00:01,000 --> 00:00:02,000\nご視聴ありがとうございました\n\n"
            "2\n00:00:03,000 --> 00:00:04,000\nおはよう\n\n"
        ).encode()

        document = translate_srts.clean_document(translate_srts.parse_srt(raw))

        self.assertEqual([cue.number for cue in document.cues], ["1"])
        self.assertEqual(document.cues[0].timing, "00:00:03,000 --> 00:00:04,000")
        self.assertEqual(document.cues[0].text, "おはよう")

    def test_clean_subtitle_text_compresses_repeated_vocalizations(self):
        self.assertEqual(translate_srts.clean_subtitle_text("あ、あ、あ、あ、あ"), "あ、あ")
        self.assertEqual(translate_srts.clean_subtitle_text("ハッハッハッハッハッ"), "ハッハッ")
        self.assertEqual(translate_srts.clean_subtitle_text("あ～～～～～～"), "あ～")
        self.assertIsNone(translate_srts.clean_subtitle_text("ご視聴ありがとうございました"))

    def test_clean_subtitle_text_compresses_repeated_transcription_glitches(self):
        self.assertEqual(translate_srts.clean_subtitle_text("手の" * 30), "手の手の")
        self.assertEqual(translate_srts.clean_subtitle_text("あなたはあなたが" + ("あなたを" * 20)), "あなたはあなたがあなたをあなたを")

    def test_clean_document_limits_consecutive_duplicate_vocalization_cues(self):
        raw = (
            "1\n00:00:01,000 --> 00:00:02,000\nん\n\n"
            "2\n00:00:02,000 --> 00:00:03,000\nん\n\n"
            "3\n00:00:03,000 --> 00:00:04,000\nん\n\n"
            "4\n00:00:04,000 --> 00:00:05,000\nおはよう\n\n"
        ).encode()

        document = translate_srts.clean_document(translate_srts.parse_srt(raw))

        self.assertEqual([cue.text for cue in document.cues], ["ん", "ん", "おはよう"])
        self.assertEqual([cue.number for cue in document.cues], ["1", "2", "3"])

    def test_clean_translated_text_compresses_repeated_translation_output(self):
        self.assertEqual(translate_srts.clean_translated_text("哈啊，哈啊，哈啊，哈啊"), "哈啊，哈啊")
        self.assertEqual(translate_srts.clean_translated_text("有了有了有了有了有了啊"), "有了，有了啊")
        self.assertEqual(translate_srts.clean_translated_text("Ah, ah, ah, ah."), "Ah, ah.")
        self.assertEqual(translate_srts.clean_translated_text("1、2、3、4、5、5、5、5、5、5"), "1、2、3、4、5、5")
        self.assertIsNone(translate_srts.clean_translated_text(""))


class PathSafetyTests(unittest.TestCase):
    def test_output_root_must_not_be_inside_source_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            output = source / "translated"
            source.mkdir()

            with self.assertRaises(ValueError):
                translate_srts.ensure_safe_roots(source, output)

    def test_target_path_keeps_relative_path_and_filename(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            output = Path(tmp) / "out"
            file_path = source / "movies_0" / "sample.srt"
            file_path.parent.mkdir(parents=True)
            file_path.write_text("", encoding="utf-8")

            target = translate_srts.target_path_for(file_path, source, output, "zh-CN")

            self.assertEqual(target, output / "zh-CN" / "movies_0" / "sample.srt")


class CodexTranslationTests(unittest.TestCase):
    def test_parse_codex_json_output_ignores_cli_noise(self):
        noisy = 'log line\n{"translations":[{"id":1,"text":"旧"}]}\ntokens used\n{"translations":[{"id":1,"text":"新"}]}\n'

        result = translate_srts.parse_codex_json_output(noisy, "translations")

        self.assertEqual(result["translations"][0]["text"], "新")

    def test_call_codex_translate_builds_schema_constrained_command(self):
        completed = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps({"translations": [{"id": 1, "text": "你好"}]}),
            stderr="",
        )

        with patch("translate_srts.subprocess.run", return_value=completed) as run_mock:
            result = translate_srts.call_codex_translate(
                [(1, "こんにちは")],
                "zh-CN",
                model="gpt-test",
                codex_bin="codex",
                schema_path=Path("schema.json"),
                timeout=30,
            )

        cmd = run_mock.call_args.args[0]
        self.assertEqual(result, {1: "你好"})
        self.assertIn("--output-schema", cmd)
        self.assertIn("schema.json", cmd)
        self.assertIn("-a", cmd)
        self.assertIn("never", cmd)
        self.assertIn("--model", cmd)
        self.assertIn("gpt-test", cmd)
        self.assertIn("--sandbox", cmd)
        self.assertIn("read-only", cmd)
        self.assertNotIn("--ask-for-approval", cmd)
        self.assertEqual(run_mock.call_args.kwargs["timeout"], 30)
        self.assertEqual(run_mock.call_args.kwargs["input"], "")

    def test_call_codex_translate_multi_builds_schema_constrained_command(self):
        completed = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps({"translations": [{"id": 1, "zh-CN": "你好", "en": "Hello"}]}),
            stderr="",
        )

        with patch("translate_srts.subprocess.run", return_value=completed) as run_mock:
            result = translate_srts.call_codex_translate_multi(
                [(1, "こんにちは")],
                ("zh-CN", "en"),
                model="gpt-test",
                codex_bin="codex",
                schema_path=Path("multi-schema.json"),
                timeout=30,
            )

        cmd = run_mock.call_args.args[0]
        self.assertEqual(result, {"zh-CN": {1: "你好"}, "en": {1: "Hello"}})
        self.assertIn("--output-schema", cmd)
        self.assertIn("multi-schema.json", cmd)
        self.assertIn("zh-CN", cmd[-1])
        self.assertIn("en", cmd[-1])


class AnthropicTranslationTests(unittest.TestCase):
    def test_call_anthropic_translate_multi_builds_claude_code_command(self):
        completed = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps({"translations": [{"id": 1, "zh-CN": "你好", "en": "Hello"}]}),
            stderr="",
        )

        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "api-key"}, clear=False):
            with patch("translate_srts.subprocess.run", return_value=completed) as run_mock:
                result = translate_srts.call_anthropic_translate_multi(
                    [(1, "こんにちは")],
                    ("zh-CN", "en"),
                    model="haiku",
                    anthropic_bin="claude",
                    schema_path=Path("codex_multi_translation.schema.json"),
                    timeout=30,
                    use_api_key=False,
                )

        cmd = run_mock.call_args.args[0]
        env = run_mock.call_args.kwargs["env"]
        self.assertEqual(result, {"zh-CN": {1: "你好"}, "en": {1: "Hello"}})
        self.assertEqual(cmd[:4], ["claude", "-p", "--model", "haiku"])
        self.assertNotIn("--json-schema", cmd)
        self.assertIn("--tools", cmd)
        self.assertIn("", cmd)
        self.assertIn("zh-CN", cmd[-1])
        self.assertIn("en", cmd[-1])
        self.assertIn("Required JSON shape", cmd[-1])
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertEqual(run_mock.call_args.kwargs["timeout"], 30)

    def test_call_anthropic_extract_tags_uses_anthropic_tag_model(self):
        completed = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps({"tags_zh": ["护士"], "tags_en": ["nurse"]}),
            stderr="",
        )

        with patch("translate_srts.subprocess.run", return_value=completed) as run_mock:
            result = translate_srts.call_anthropic_extract_tags(
                Path("sample.srt"),
                ["看護師"],
                model="haiku",
                anthropic_bin="claude",
                schema_path=Path("codex_tags.schema.json"),
                timeout=30,
            )

        cmd = run_mock.call_args.args[0]
        self.assertEqual(result, {"tags_zh": ["护士"], "tags_en": ["nurse"]})
        self.assertEqual(cmd[:4], ["claude", "-p", "--model", "haiku"])
        self.assertNotIn("--json-schema", cmd)
        self.assertIn("sample.srt", cmd[-1])
        self.assertIn("Required JSON object keys", cmd[-1])
        self.assertIn("tags_zh and tags_en must be top-level arrays", cmd[-1])


class ProviderConfigTests(unittest.TestCase):
    def test_default_provider_is_kimi_cli_first(self):
        parser = translate_srts.build_arg_parser()
        args = parser.parse_args([])

        self.assertEqual(args.provider, "kimi-cli-first")
        self.assertEqual(args.kimi_cli_bin, "kimi")
        self.assertEqual(args.kimi_cli_base_url, "https://api.kimi.com/coding/v1")
        self.assertEqual(args.kimi_cli_model, "kimi-for-coding")
        self.assertEqual(args.anthropic_model, "haiku")
        self.assertIsNone(args.anthropic_tag_model)
        self.assertEqual(args.anthropic_bin, "claude")

    def test_provider_arguments_parse(self):
        parser = translate_srts.build_arg_parser()
        args = parser.parse_args(["--provider", "kimi-cli", "--kimi-cli-model", "kimi-for-coding", "--file-list", "files.txt", "--workers", "2"])

        self.assertEqual(args.provider, "kimi-cli")
        self.assertEqual(args.kimi_cli_model, "kimi-for-coding")
        self.assertEqual(args.file_list, Path("files.txt"))
        self.assertEqual(args.workers, 2)
        self.assertEqual(args.kimi_recheck_minutes, 30)
        self.assertTrue(args.both_providers_wait)

    def test_anthropic_provider_arguments_parse(self):
        parser = translate_srts.build_arg_parser()
        args = parser.parse_args(["--provider", "anthropic", "--anthropic-model", "haiku", "--anthropic-tag-model", "sonnet"])

        self.assertEqual(args.provider, "anthropic")
        self.assertEqual(args.anthropic_model, "haiku")
        self.assertEqual(args.anthropic_tag_model, "sonnet")

    def test_default_workers_is_one(self):
        parser = translate_srts.build_arg_parser()
        args = parser.parse_args([])

        self.assertEqual(args.workers, 1)

    def test_workers_must_be_positive(self):
        parser = translate_srts.build_arg_parser()

        with self.assertRaises(SystemExit):
            parser.parse_args(["--workers", "0"])

    def test_load_kimi_api_key_prefers_environment(self):
        with patch.dict(os.environ, {"KIMI_API_KEY": "env-key"}, clear=False):
            self.assertEqual(translate_srts.load_kimi_api_key(None), "env-key")
        with patch.dict(os.environ, {"MOONSHOT_API_KEY": "moonshot-env-key"}, clear=True):
            self.assertEqual(translate_srts.load_kimi_api_key(None), "moonshot-env-key")

    def test_load_kimi_api_key_reads_plain_or_env_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            plain = Path(tmp) / "kimi.key"
            plain.write_text("file-key\n", encoding="utf-8")
            env_file = Path(tmp) / ".env"
            env_file.write_text("OTHER=x\nMOONSHOT_API_KEY='dotenv-key'\n", encoding="utf-8")

            with patch.dict(os.environ, {}, clear=True):
                self.assertEqual(translate_srts.load_kimi_api_key(plain), "file-key")
                self.assertEqual(translate_srts.load_kimi_api_key(env_file), "dotenv-key")

    def test_load_kimi_api_key_reads_default_dotenv_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            dotenv = Path(tmp) / ".env"
            dotenv.write_text("KIMI_API_KEY=default-dotenv-key\n", encoding="utf-8")

            with patch.dict(os.environ, {}, clear=True), patch("translate_srts.Path.cwd", return_value=Path(tmp)):
                self.assertEqual(translate_srts.load_kimi_api_key(None), "default-dotenv-key")


class KimiClientTests(unittest.TestCase):
    def test_kimi_translate_posts_openai_compatible_request(self):
        response = {
            "choices": [
                {
                    "message": {
                        "content": json.dumps({"translations": [{"id": 1, "text": "你好"}]})
                    }
                }
            ]
        }
        seen = {}

        def fake_urlopen(request, timeout):
            seen["url"] = request.full_url
            seen["method"] = request.get_method()
            seen["headers"] = dict(request.header_items())
            seen["body"] = json.loads(request.data.decode("utf-8"))
            seen["timeout"] = timeout
            return FakeHTTPResponse(response)

        client = translate_srts.KimiClient(api_key="secret", base_url="https://api.moonshot.ai/v1")
        with patch("translate_srts.urllib.request.urlopen", side_effect=fake_urlopen):
            result = client.translate([(1, "こんにちは")], "zh-CN", model="kimi-k2.5", timeout=30)

        self.assertEqual(result, {1: "你好"})
        self.assertEqual(seen["url"], "https://api.moonshot.ai/v1/chat/completions")
        self.assertEqual(seen["method"], "POST")
        self.assertEqual(seen["headers"]["Authorization"], "Bearer secret")
        self.assertEqual(seen["body"]["model"], "kimi-k2.5")
        self.assertIn("こんにちは", seen["body"]["messages"][1]["content"])
        self.assertEqual(seen["timeout"], 30)

    def test_kimi_balance_parses_available_balance(self):
        client = translate_srts.KimiClient(api_key="secret", base_url="https://api.moonshot.ai/v1")

        with patch("translate_srts.urllib.request.urlopen", return_value=FakeHTTPResponse({"data": {"available_balance": "1.25"}})):
            balance = client.get_balance(timeout=3)

        self.assertEqual(balance["available_balance"], "1.25")

    def test_kimi_429_maps_to_rate_limit_error(self):
        error = HTTPError(
            "https://api.moonshot.ai/v1/chat/completions",
            429,
            "Too Many Requests",
            {"Retry-After": "12"},
            BytesIO(b'{"error":"rate limit"}'),
        )
        client = translate_srts.KimiClient(api_key="secret", base_url="https://api.moonshot.ai/v1")

        with patch("translate_srts.urllib.request.urlopen", side_effect=error):
            with self.assertRaises(translate_srts.ProviderRateLimitError) as cm:
                client.translate([(1, "こんにちは")], "zh-CN", model="kimi-k2.5", timeout=30)

        self.assertEqual(cm.exception.retry_after_seconds, 12)


class KimiCliClientTests(unittest.TestCase):
    def test_kimi_cli_translate_multi_uses_quiet_prompt_and_environment(self):
        completed = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps({"translations": [{"id": 1, "zh-CN": "你好", "en": "Hello"}]}),
            stderr="",
        )

        with patch("translate_srts.subprocess.run", return_value=completed) as run_mock:
            client = translate_srts.KimiCliClient(
                api_key="secret",
                base_url="https://api.kimi.com/coding/v1",
                kimi_bin="kimi",
            )
            result = client.translate_multi([(1, "こんにちは")], ("zh-CN", "en"), model="kimi-for-coding", timeout=30)

        cmd = run_mock.call_args.args[0]
        env = run_mock.call_args.kwargs["env"]
        prompt = cmd[-1]
        self.assertEqual(result, {"zh-CN": {1: "你好"}, "en": {1: "Hello"}})
        self.assertEqual(cmd[:5], ["kimi", "--quiet", "--no-thinking", "--max-steps-per-turn", "1"])
        self.assertIn("--prompt", cmd)
        self.assertIn("Do not read files", prompt)
        self.assertIn("Return JSON only", prompt)
        self.assertEqual(env["KIMI_BASE_URL"], "https://api.kimi.com/coding/v1")
        self.assertEqual(env["KIMI_API_KEY"], "secret")
        self.assertEqual(env["KIMI_MODEL_NAME"], "kimi-for-coding")
        self.assertEqual(env["KIMI_CLI_NO_AUTO_UPDATE"], "1")
        self.assertEqual(run_mock.call_args.kwargs["timeout"], 30)

    def test_kimi_cli_translate_and_extract_tags_parse_json(self):
        outputs = [
            subprocess.CompletedProcess(
                args=[],
                returncode=0,
                stdout=json.dumps({"translations": [{"id": 1, "text": "你好"}]}),
                stderr="",
            ),
            subprocess.CompletedProcess(
                args=[],
                returncode=0,
                stdout=json.dumps({"tags_zh": ["护士"], "tags_en": ["nurse"]}),
                stderr="",
            ),
        ]
        client = translate_srts.KimiCliClient(api_key="secret", base_url="https://api.kimi.com/coding/v1", kimi_bin="kimi")

        with patch("translate_srts.subprocess.run", side_effect=outputs):
            self.assertEqual(client.translate([(1, "こんにちは")], "zh-CN", model="kimi-for-coding", timeout=30), {1: "你好"})
            self.assertEqual(
                client.extract_tags(Path("sample.srt"), ["看護師"], model="kimi-for-coding", timeout=30),
                {"tags_zh": ["护士"], "tags_en": ["nurse"]},
            )

    def test_kimi_cli_quota_like_stderr_maps_to_quota_error(self):
        error = subprocess.CalledProcessError(
            returncode=1,
            cmd=["kimi"],
            output="",
            stderr="access_terminated: only available for Coding Agents",
        )
        client = translate_srts.KimiCliClient(api_key="secret", base_url="https://api.kimi.com/coding/v1", kimi_bin="kimi")

        with patch("translate_srts.subprocess.run", side_effect=error):
            with self.assertRaises(translate_srts.ProviderQuotaError):
                client.translate([(1, "こんにちは")], "zh-CN", model="kimi-for-coding", timeout=30)

    def test_kimi_cli_resume_only_failure_maps_to_quota_error(self):
        error = subprocess.CalledProcessError(
            returncode=1,
            cmd=["kimi"],
            output="",
            stderr="\nTo resume this session: kimi -r 7efe811e-fe38-4d47-843c-055e332a0fe4\n",
        )
        client = translate_srts.KimiCliClient(api_key="secret", base_url="https://api.kimi.com/coding/v1", kimi_bin="kimi")

        with patch("translate_srts.subprocess.run", side_effect=error):
            with self.assertRaises(translate_srts.ProviderQuotaError):
                client.translate_multi([(1, "こんにちは")], ("zh-CN", "en"), model="kimi-for-coding", timeout=30)

    def test_kimi_cli_first_falls_back_when_cli_prints_resume_only_failure(self):
        calls = []

        class KimiCli:
            supports_balance = False

            def translate_multi(self, cues, targets, *, model, timeout):
                calls.append(("kimi-cli", tuple(targets)))
                raise translate_srts.ProviderQuotaError("Kimi CLI failed (1): To resume this session: kimi -r abc")

        def codex_multi(cues, targets, **_kwargs):
            calls.append(("codex", tuple(targets)))
            return {"zh-CN": {1: "你好"}, "en": {1: "Hello"}}

        router = translate_srts.ProviderRouter(
            provider="kimi-cli-first",
            kimi_client=KimiCli(),
            kimi_model="kimi-for-coding",
            kimi_tag_model="kimi-for-coding",
            codex_translate_func=lambda *_args, **_kwargs: {},
            codex_tag_func=lambda *_args, **_kwargs: {},
            codex_translate_multi_func=codex_multi,
            codex_model=None,
            codex_tag_model="gpt-5.4-mini",
            kimi_min_balance=0.1,
            kimi_recheck_seconds=1800,
            both_providers_wait=True,
            clock=lambda: 0,
            sleeper=lambda _seconds: None,
            logger=lambda _message: None,
        )

        result = router.translate_multi([(1, "こんにちは")], ("zh-CN", "en"), codex_bin="codex", timeout=30)

        self.assertEqual(result, {"zh-CN": {1: "你好"}, "en": {1: "Hello"}})
        self.assertEqual(calls, [("kimi-cli", ("zh-CN", "en")), ("codex", ("zh-CN", "en"))])


class ProviderRouterTests(unittest.TestCase):
    def test_kimi_first_uses_kimi_when_available(self):
        calls = []

        class Kimi:
            def get_balance(self, timeout=30):
                return {"data": {"available_balance": "2.00"}}

            def translate(self, cues, target, *, model, timeout):
                calls.append(("kimi", model, target))
                return {1: "你好"}

        def codex(*_args, **_kwargs):
            calls.append(("codex",))
            return {1: "codex"}

        router = translate_srts.ProviderRouter(
            provider="kimi-first",
            kimi_client=Kimi(),
            kimi_model="kimi-k2.5",
            kimi_tag_model="kimi-k2.5",
            codex_translate_func=codex,
            codex_tag_func=lambda *_args, **_kwargs: {},
            codex_model=None,
            codex_tag_model="gpt-5.4-mini",
            kimi_min_balance=0.1,
            kimi_recheck_seconds=1800,
            both_providers_wait=True,
            clock=lambda: 0,
            sleeper=lambda _seconds: None,
            logger=lambda _message: None,
        )

        self.assertEqual(router.translate([(1, "こんにちは")], "zh-CN", model=None, codex_bin="codex", timeout=30), {1: "你好"})
        self.assertEqual(calls, [("kimi", "kimi-k2.5", "zh-CN")])

    def test_kimi_rate_limit_falls_back_to_codex(self):
        calls = []

        class Kimi:
            def get_balance(self, timeout=30):
                return {"data": {"available_balance": "2.00"}}

            def translate(self, cues, target, *, model, timeout):
                raise translate_srts.ProviderRateLimitError("rate limit", retry_after_seconds=60)

        def codex(cues, target, **_kwargs):
            calls.append(("codex", target))
            return {1: "codex"}

        router = translate_srts.ProviderRouter(
            provider="kimi-first",
            kimi_client=Kimi(),
            kimi_model="kimi-k2.5",
            kimi_tag_model="kimi-k2.5",
            codex_translate_func=codex,
            codex_tag_func=lambda *_args, **_kwargs: {},
            codex_model="gpt-test",
            codex_tag_model="gpt-5.4-mini",
            kimi_min_balance=0.1,
            kimi_recheck_seconds=1800,
            both_providers_wait=True,
            clock=lambda: 100,
            sleeper=lambda _seconds: None,
            logger=lambda _message: None,
        )

        self.assertEqual(router.translate([(1, "こんにちは")], "zh-CN", model=None, codex_bin="codex", timeout=30), {1: "codex"})
        self.assertEqual(calls, [("codex", "zh-CN")])
        self.assertGreaterEqual(router.state.kimi_next_check_at, 160)

    def test_both_providers_unavailable_waits_then_switches_back_to_kimi(self):
        sleeps = []
        now = [100.0]
        balance_calls = []

        class Kimi:
            def get_balance(self, timeout=30):
                balance_calls.append(1)
                balance = "0.00" if len(balance_calls) == 1 else "2.00"
                return {"data": {"available_balance": balance}}

            def translate(self, cues, target, *, model, timeout):
                return {1: "kimi"}

        def codex(*_args, **_kwargs):
            raise RuntimeError("quota exceeded")

        def sleeper(seconds):
            sleeps.append(seconds)
            now[0] += seconds

        router = translate_srts.ProviderRouter(
            provider="kimi-first",
            kimi_client=Kimi(),
            kimi_model="kimi-k2.5",
            kimi_tag_model="kimi-k2.5",
            codex_translate_func=codex,
            codex_tag_func=lambda *_args, **_kwargs: {},
            codex_model=None,
            codex_tag_model="gpt-5.4-mini",
            kimi_min_balance=0.1,
            kimi_recheck_seconds=1800,
            both_providers_wait=True,
            clock=lambda: now[0],
            sleeper=sleeper,
            logger=lambda _message: None,
        )

        result = router.translate([(1, "こんにちは")], "zh-CN", model=None, codex_bin="codex", timeout=30)
        self.assertEqual(result, {1: "kimi"})
        self.assertEqual(sleeps, [1800])

    def test_kimi_first_tries_anthropic_after_codex_quota_failure(self):
        calls = []

        class Kimi:
            def get_balance(self, timeout=30):
                return {"data": {"available_balance": "0.00"}}

        def codex_multi(*_args, **_kwargs):
            calls.append(("codex",))
            raise RuntimeError("quota exceeded")

        def anthropic_multi(cues, targets, *, model, anthropic_bin, timeout, use_api_key):
            calls.append(("anthropic", model, tuple(targets), use_api_key))
            return {"zh-CN": {1: "你好"}, "en": {1: "Hello"}}

        router = translate_srts.ProviderRouter(
            provider="kimi-first",
            kimi_client=Kimi(),
            kimi_model="kimi-k2.5",
            kimi_tag_model="kimi-k2.5",
            codex_translate_func=lambda *_args, **_kwargs: {},
            codex_tag_func=lambda *_args, **_kwargs: {},
            codex_translate_multi_func=codex_multi,
            codex_model=None,
            codex_tag_model="gpt-5.4-mini",
            kimi_min_balance=0.1,
            kimi_recheck_seconds=1800,
            both_providers_wait=True,
            clock=lambda: 100,
            sleeper=lambda _seconds: None,
            logger=lambda _message: None,
            anthropic_translate_multi_func=anthropic_multi,
            anthropic_model="haiku",
            anthropic_bin="claude",
            anthropic_use_api_key=False,
        )

        result = router.translate_multi([(1, "こんにちは")], ("zh-CN", "en"), codex_bin="codex", timeout=30)

        self.assertEqual(result, {"zh-CN": {1: "你好"}, "en": {1: "Hello"}})
        self.assertEqual(calls, [("codex",), ("anthropic", "haiku", ("zh-CN", "en"), False)])

    def test_kimi_cli_first_tries_kimi_without_balance_check(self):
        calls = []

        class KimiCli:
            supports_balance = False

            def get_balance(self, timeout=30):
                raise AssertionError("CLI provider should not check balance")

            def translate(self, cues, target, *, model, timeout):
                calls.append(("kimi-cli", model, target))
                return {1: "你好"}

        def codex(*_args, **_kwargs):
            calls.append(("codex",))
            return {1: "codex"}

        router = translate_srts.ProviderRouter(
            provider="kimi-cli-first",
            kimi_client=KimiCli(),
            kimi_model="kimi-for-coding",
            kimi_tag_model="kimi-for-coding",
            codex_translate_func=codex,
            codex_tag_func=lambda *_args, **_kwargs: {},
            codex_model=None,
            codex_tag_model="gpt-5.4-mini",
            kimi_min_balance=0.1,
            kimi_recheck_seconds=1800,
            both_providers_wait=True,
            clock=lambda: 0,
            sleeper=lambda _seconds: None,
            logger=lambda _message: None,
        )

        self.assertEqual(router.translate([(1, "こんにちは")], "zh-CN", model=None, codex_bin="codex", timeout=30), {1: "你好"})
        self.assertEqual(calls, [("kimi-cli", "kimi-for-coding", "zh-CN")])

    def test_kimi_cli_first_falls_back_to_codex_but_kimi_cli_does_not(self):
        class KimiCli:
            supports_balance = False

            def translate(self, cues, target, *, model, timeout):
                raise translate_srts.ProviderQuotaError("quota exhausted")

        def codex(cues, target, **_kwargs):
            return {1: "codex"}

        first_router = translate_srts.ProviderRouter(
            provider="kimi-cli-first",
            kimi_client=KimiCli(),
            kimi_model="kimi-for-coding",
            kimi_tag_model="kimi-for-coding",
            codex_translate_func=codex,
            codex_tag_func=lambda *_args, **_kwargs: {},
            codex_model=None,
            codex_tag_model="gpt-5.4-mini",
            kimi_min_balance=0.1,
            kimi_recheck_seconds=1800,
            both_providers_wait=True,
            clock=lambda: 0,
            sleeper=lambda _seconds: None,
            logger=lambda _message: None,
        )
        only_router = translate_srts.ProviderRouter(
            provider="kimi-cli",
            kimi_client=KimiCli(),
            kimi_model="kimi-for-coding",
            kimi_tag_model="kimi-for-coding",
            codex_translate_func=codex,
            codex_tag_func=lambda *_args, **_kwargs: {},
            codex_model=None,
            codex_tag_model="gpt-5.4-mini",
            kimi_min_balance=0.1,
            kimi_recheck_seconds=1800,
            both_providers_wait=True,
            clock=lambda: 0,
            sleeper=lambda _seconds: None,
            logger=lambda _message: None,
        )

        self.assertEqual(first_router.translate([(1, "こんにちは")], "zh-CN", model=None, codex_bin="codex", timeout=30), {1: "codex"})
        with self.assertRaises(translate_srts.ProviderQuotaError):
            only_router.translate([(1, "こんにちは")], "zh-CN", model=None, codex_bin="codex", timeout=30)

    def test_kimi_cli_response_error_stays_on_retry_path_instead_of_codex_fallback(self):
        calls = []

        class KimiCli:
            supports_balance = False

            def translate_multi(self, cues, targets, *, model, timeout):
                calls.append(("kimi-cli", tuple(targets)))
                raise translate_srts.ProviderResponseError("missing translations JSON")

        def codex_multi(*_args, **_kwargs):
            calls.append(("codex",))
            return {"zh-CN": {1: "codex"}, "en": {1: "codex"}}

        router = translate_srts.ProviderRouter(
            provider="kimi-cli-first",
            kimi_client=KimiCli(),
            kimi_model="kimi-for-coding",
            kimi_tag_model="kimi-for-coding",
            codex_translate_func=lambda *_args, **_kwargs: {},
            codex_tag_func=lambda *_args, **_kwargs: {},
            codex_translate_multi_func=codex_multi,
            codex_model=None,
            codex_tag_model="gpt-5.4-mini",
            kimi_min_balance=0.1,
            kimi_recheck_seconds=1800,
            both_providers_wait=True,
            clock=lambda: 0,
            sleeper=lambda _seconds: None,
            logger=lambda _message: None,
        )

        with self.assertRaises(translate_srts.ProviderResponseError):
            router.translate_multi([(1, "こんにちは")], ("zh-CN", "en"), model=None, codex_bin="codex", timeout=30)
        self.assertEqual(calls, [("kimi-cli", ("zh-CN", "en"))])

    def test_kimi_cli_tag_response_error_falls_back_to_codex_in_first_mode(self):
        calls = []

        class KimiCli:
            supports_balance = False

            def extract_tags(self, source_file, sampled_lines, *, model, timeout):
                calls.append(("kimi-cli-tags", model))
                raise translate_srts.ProviderResponseError("missing tags_zh JSON")

        def codex_tags(source_file, sampled_lines, **_kwargs):
            calls.append(("codex-tags", source_file.name))
            return {"tags_zh": ["护士"], "tags_en": ["nurse"]}

        router = translate_srts.ProviderRouter(
            provider="kimi-cli-first",
            kimi_client=KimiCli(),
            kimi_model="kimi-for-coding",
            kimi_tag_model="kimi-for-coding",
            codex_translate_func=lambda *_args, **_kwargs: {},
            codex_tag_func=codex_tags,
            codex_model=None,
            codex_tag_model="gpt-5.4-mini",
            kimi_min_balance=0.1,
            kimi_recheck_seconds=1800,
            both_providers_wait=True,
            clock=lambda: 0,
            sleeper=lambda _seconds: None,
            logger=lambda _message: None,
        )

        result = router.extract_tags(Path("sample.srt"), ["看護師"], codex_bin="codex", timeout=30)

        self.assertEqual(result, {"tags_zh": ["护士"], "tags_en": ["nurse"]})
        self.assertEqual(calls, [("kimi-cli-tags", "kimi-for-coding"), ("codex-tags", "sample.srt")])

    def test_kimi_cli_tag_response_error_does_not_fallback_in_kimi_cli_only_mode(self):
        class KimiCli:
            supports_balance = False

            def extract_tags(self, source_file, sampled_lines, *, model, timeout):
                raise translate_srts.ProviderResponseError("missing tags_zh JSON")

        router = translate_srts.ProviderRouter(
            provider="kimi-cli",
            kimi_client=KimiCli(),
            kimi_model="kimi-for-coding",
            kimi_tag_model="kimi-for-coding",
            codex_translate_func=lambda *_args, **_kwargs: {},
            codex_tag_func=lambda *_args, **_kwargs: {"tags_zh": ["codex"]},
            codex_model=None,
            codex_tag_model="gpt-5.4-mini",
            kimi_min_balance=0.1,
            kimi_recheck_seconds=1800,
            both_providers_wait=True,
            clock=lambda: 0,
            sleeper=lambda _seconds: None,
            logger=lambda _message: None,
        )

        with self.assertRaises(translate_srts.ProviderResponseError):
            router.extract_tags(Path("sample.srt"), ["看護師"], codex_bin="codex", timeout=30)


class ProcessingTests(unittest.TestCase):
    def test_load_file_list_accepts_absolute_and_relative_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            source_root = Path(tmp) / "source"
            source_root.mkdir()
            first = source_root / "movie" / "one.srt"
            second = source_root / "two.srt"
            first.parent.mkdir()
            first.write_text("", encoding="utf-8")
            second.write_text("", encoding="utf-8")
            file_list = Path(tmp) / "files.txt"
            file_list.write_text(f"# comment\nmovie/one.srt\n\n{second}\n", encoding="utf-8")

            files = translate_srts.load_file_list(file_list, source_root)

            self.assertEqual(files, [first.resolve(), second.resolve()])

    def test_load_file_list_rejects_paths_outside_source_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            source_root = Path(tmp) / "source"
            outside = Path(tmp) / "outside.srt"
            source_root.mkdir()
            outside.write_text("", encoding="utf-8")
            file_list = Path(tmp) / "files.txt"
            file_list.write_text(str(outside), encoding="utf-8")

            with self.assertRaises(ValueError):
                translate_srts.load_file_list(file_list, source_root)

    def test_job_store_accepts_status_updates_from_multiple_threads(self):
        with tempfile.TemporaryDirectory() as tmp:
            output_root = Path(tmp) / "out"
            store = translate_srts.JobStore(output_root)
            source_root = Path(tmp) / "source"
            source_root.mkdir()
            sources = [source_root / f"{idx}.srt" for idx in range(2)]
            for source in sources:
                source.write_text("", encoding="utf-8")

            def worker(source):
                for target in ("zh-CN", "en"):
                    store.set_status(
                        source_path=source,
                        target=target,
                        target_path=output_root / target / source.name,
                        status="done",
                    )

            threads = [threading.Thread(target=worker, args=(source,)) for source in sources]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            store.close()

            self.assertTrue((output_root / "metadata" / "jobs.sqlite").exists())

    def test_process_file_writes_translation_and_skips_existing_without_force(self):
        with tempfile.TemporaryDirectory() as tmp:
            source_root = Path(tmp) / "source"
            output_root = Path(tmp) / "out"
            source_file = source_root / "movie" / "sample.srt"
            source_file.parent.mkdir(parents=True)
            source_file.write_text("1\n00:00:01,000 --> 00:00:02,000\nこんにちは\n\n", encoding="utf-8")

            calls = []

            def translator(cues, target, **_kwargs):
                calls.append((tuple(cues), target))
                return {1: "你好"}

            first = translate_srts.process_file(
                source_file,
                source_root,
                output_root,
                ("zh-CN",),
                force=False,
                translate_func=translator,
                dry_run=False,
            )
            second = translate_srts.process_file(
                source_file,
                source_root,
                output_root,
                ("zh-CN",),
                force=False,
                translate_func=translator,
                dry_run=False,
            )

            target_file = output_root / "zh-CN" / "movie" / "sample.srt"
            self.assertEqual(first[0].action, "written")
            self.assertEqual(second[0].action, "skip-existing")
            self.assertEqual(len(calls), 1)
            self.assertEqual(target_file.read_text(encoding="utf-8"), "1\n00:00:01,000 --> 00:00:02,000\n你好\n\n")

    def test_process_file_force_rewrites_existing_translation(self):
        with tempfile.TemporaryDirectory() as tmp:
            source_root = Path(tmp) / "source"
            output_root = Path(tmp) / "out"
            source_file = source_root / "sample.srt"
            source_root.mkdir()
            source_file.write_text("1\n00:00:01,000 --> 00:00:02,000\nこんにちは\n\n", encoding="utf-8")

            def translator(cues, target, **_kwargs):
                return {1: "重写"}

            target_file = output_root / "zh-CN" / "sample.srt"
            target_file.parent.mkdir(parents=True)
            target_file.write_text("old", encoding="utf-8")

            result = translate_srts.process_file(
                source_file,
                source_root,
                output_root,
                ("zh-CN",),
                force=True,
                translate_func=translator,
                dry_run=False,
            )

            self.assertEqual(result[0].action, "written")
            self.assertEqual(target_file.read_text(encoding="utf-8"), "1\n00:00:01,000 --> 00:00:02,000\n重写\n\n")

    def test_process_file_emits_batch_progress_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            source_root = Path(tmp) / "source"
            output_root = Path(tmp) / "out"
            source_file = source_root / "sample.srt"
            source_root.mkdir()
            source_file.write_text(
                "1\n00:00:01,000 --> 00:00:02,000\nこんにちは\n\n"
                "2\n00:00:03,000 --> 00:00:04,000\nありがとう\n\n"
                "3\n00:00:05,000 --> 00:00:06,000\nおはよう\n\n",
                encoding="utf-8",
            )
            messages = []

            def translator(cues, target, **_kwargs):
                return {cue_id: f"{target}-{cue_id}" for cue_id, _text in cues}

            translate_srts.process_file(
                source_file,
                source_root,
                output_root,
                ("zh-CN",),
                force=False,
                translate_func=translator,
                dry_run=False,
                batch_size=2,
                progress_label="[1/1] sample.srt",
                logger=messages.append,
            )

            self.assertIn("[1/1] sample.srt translating zh-CN 3 ja cues in 2 batches", messages)
            self.assertIn("[1/1] sample.srt translating zh-CN batch 1/2 (2 cues)", messages)
            self.assertIn("[1/1] sample.srt translating zh-CN batch 2/2 (1 cues)", messages)
            self.assertTrue(any(message.startswith("[1/1] sample.srt written zh-CN") for message in messages))

    def test_process_file_multi_target_writes_zh_and_en_with_one_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            source_root = Path(tmp) / "source"
            output_root = Path(tmp) / "out"
            source_file = source_root / "sample.srt"
            source_root.mkdir()
            source_file.write_text("1\n00:00:01,000 --> 00:00:02,000\nこんにちは\n\n", encoding="utf-8")
            calls = []
            messages = []

            def multi_translator(cues, targets, **_kwargs):
                calls.append((tuple(cues), tuple(targets)))
                return {"zh-CN": {1: "你好"}, "en": {1: "Hello"}}

            results = translate_srts.process_file(
                source_file,
                source_root,
                output_root,
                ("zh-CN", "en"),
                force=False,
                translate_multi_func=multi_translator,
                dry_run=False,
                progress_label="[1/1] sample.srt",
                logger=messages.append,
            )

            self.assertEqual(calls, [(((1, "こんにちは"),), ("zh-CN", "en"))])
            self.assertEqual([result.action for result in results], ["written", "written"])
            self.assertIn("你好", (output_root / "zh-CN" / "sample.srt").read_text(encoding="utf-8"))
            self.assertIn("Hello", (output_root / "en" / "sample.srt").read_text(encoding="utf-8"))
            self.assertTrue(any("multi-target translating zh-CN,en batch 1/1" in message for message in messages))

    def test_process_file_multi_target_only_translates_missing_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            source_root = Path(tmp) / "source"
            output_root = Path(tmp) / "out"
            source_file = source_root / "sample.srt"
            source_root.mkdir()
            source_file.write_text("1\n00:00:01,000 --> 00:00:02,000\nこんにちは\n\n", encoding="utf-8")
            existing = output_root / "zh-CN" / "sample.srt"
            existing.parent.mkdir(parents=True)
            existing.write_text("old zh", encoding="utf-8")
            single_calls = []
            multi_calls = []

            def translator(cues, target, **_kwargs):
                single_calls.append((tuple(cues), target))
                return {1: "Hello"}

            def multi_translator(cues, targets, **_kwargs):
                multi_calls.append((tuple(cues), tuple(targets)))
                return {"zh-CN": {1: "你好"}, "en": {1: "Hello"}}

            results = translate_srts.process_file(
                source_file,
                source_root,
                output_root,
                ("zh-CN", "en"),
                force=False,
                translate_func=translator,
                translate_multi_func=multi_translator,
                dry_run=False,
            )

            self.assertEqual([result.action for result in results], ["skip-existing", "written"])
            self.assertEqual(single_calls, [(((1, "こんにちは"),), "en")])
            self.assertEqual(multi_calls, [])
            self.assertEqual(existing.read_text(encoding="utf-8"), "old zh")
            self.assertIn("Hello", (output_root / "en" / "sample.srt").read_text(encoding="utf-8"))

    def test_process_file_retries_failed_batch_before_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            source_root = Path(tmp) / "source"
            output_root = Path(tmp) / "out"
            source_file = source_root / "sample.srt"
            source_root.mkdir()
            source_file.write_text("1\n00:00:01,000 --> 00:00:02,000\nこんにちは\n\n", encoding="utf-8")
            attempts = []
            sleeps = []
            messages = []

            def translator(cues, target, **_kwargs):
                attempts.append(1)
                if len(attempts) < 3:
                    raise RuntimeError("temporary json failure")
                return {1: "你好"}

            translate_srts.process_file(
                source_file,
                source_root,
                output_root,
                ("zh-CN",),
                force=False,
                translate_func=translator,
                dry_run=False,
                retry_sleeper=sleeps.append,
                logger=messages.append,
                progress_label="[1/1] sample.srt",
            )

            self.assertEqual(len(attempts), 3)
            self.assertEqual(sleeps, [10, 30])
            self.assertTrue(any("retry batch zh-CN 1/1 attempt 2" in message for message in messages))

    def test_process_file_splits_large_batch_after_retries_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            source_root = Path(tmp) / "source"
            output_root = Path(tmp) / "out"
            source_file = source_root / "sample.srt"
            source_root.mkdir()
            source_file.write_text(
                "".join(
                    f"{idx}\n00:00:{idx:02d},000 --> 00:00:{idx:02d},500\nこんにちは\n\n"
                    for idx in range(1, 26)
                ),
                encoding="utf-8",
            )
            batch_sizes = []
            messages = []

            def translator(cues, target, **_kwargs):
                batch_sizes.append(len(cues))
                if len(cues) > 20:
                    raise RuntimeError("too large")
                return {cue_id: "你好" for cue_id, _text in cues}

            translate_srts.process_file(
                source_file,
                source_root,
                output_root,
                ("zh-CN",),
                force=False,
                translate_func=translator,
                dry_run=False,
                batch_size=25,
                retry_sleeper=lambda _seconds: None,
                logger=messages.append,
                progress_label="[1/1] sample.srt",
            )

            self.assertEqual(batch_sizes[:4], [25, 25, 25, 25])
            self.assertIn(12, batch_sizes)
            self.assertIn(13, batch_sizes)
            self.assertTrue(any("split batch zh-CN 1/1 size=25 -> 12+13" in message for message in messages))

    def test_process_file_cleans_translated_repeated_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            source_root = Path(tmp) / "source"
            output_root = Path(tmp) / "out"
            source_file = source_root / "sample.srt"
            source_root.mkdir()
            source_file.write_text(
                "1\n00:00:01,000 --> 00:00:02,000\nああああ\n\n"
                "2\n00:00:03,000 --> 00:00:04,000\nいくいく\n\n",
                encoding="utf-8",
            )

            def translator(cues, target, **_kwargs):
                return {
                    1: "哈啊，哈啊，哈啊，哈啊",
                    2: "有了有了有了有了有了啊",
                }

            translate_srts.process_file(
                source_file,
                source_root,
                output_root,
                ("zh-CN",),
                force=False,
                translate_func=translator,
                dry_run=False,
            )

            target_file = output_root / "zh-CN" / "sample.srt"
            output = target_file.read_text(encoding="utf-8")
            self.assertIn("哈啊，哈啊", output)
            self.assertIn("有了，有了啊", output)
            self.assertNotIn("哈啊，哈啊，哈啊", output)
            self.assertNotIn("有了有了有了", output)

    def test_run_with_workers_processes_multiple_files_once_and_writes_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            source_root = Path(tmp) / "source"
            output_root = Path(tmp) / "out"
            source_root.mkdir()
            for name in ("one.srt", "two.srt"):
                (source_root / name).write_text("1\n00:00:01,000 --> 00:00:02,000\nこんにちは\n\n", encoding="utf-8")
            metrics_path = Path(tmp) / "metrics.json"
            args = Namespace(
                source_root=source_root,
                output_root=output_root,
                targets=("zh-CN", "en"),
                provider="codex",
                model=None,
                tag_model="gpt-5.4-mini",
                kimi_model="kimi-k2.5",
                kimi_tag_model=None,
                kimi_base_url="https://api.moonshot.ai/v1",
                kimi_cli_bin="kimi",
                kimi_cli_base_url="https://api.kimi.com/coding/v1",
                kimi_cli_model="kimi-for-coding",
                kimi_api_key_file=None,
                kimi_min_balance=0.10,
                kimi_recheck_minutes=30,
                both_providers_wait=True,
                limit=None,
                file=None,
                file_list=None,
                batch_size=30,
                dry_run=False,
                force=False,
                resume=True,
                tag_only=False,
                extract_tags=False,
                codex_bin="codex",
                timeout=30,
                workers=2,
                metrics_json=metrics_path,
            )
            calls = []

            def fake_multi(cues, targets, **_kwargs):
                time.sleep(0.01)
                calls.append(tuple(cue_id for cue_id, _text in cues))
                return {"zh-CN": {1: "你好"}, "en": {1: "Hello"}}

            with patch("translate_srts.call_codex_translate_multi", side_effect=fake_multi):
                translate_srts.run(args)

            self.assertEqual(len(calls), 2)
            self.assertTrue((output_root / "zh-CN" / "one.srt").exists())
            self.assertTrue((output_root / "en" / "two.srt").exists())
            metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
            self.assertEqual(metrics["workers"], 2)
            self.assertEqual(metrics["provider"], "codex")
            self.assertEqual(metrics["batch_size"], 30)
            self.assertEqual(metrics["total_files"], 2)
            self.assertGreater(metrics["elapsed_seconds"], 0)
            self.assertGreater(metrics["files_per_hour"], 0)
            self.assertEqual(metrics["actions"]["written"], 4)

    def test_run_anthropic_provider_uses_anthropic_translation_and_tag_models(self):
        with tempfile.TemporaryDirectory() as tmp:
            source_root = Path(tmp) / "source"
            output_root = Path(tmp) / "out"
            source_root.mkdir()
            (source_root / "sample.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nこんにちは\n\n", encoding="utf-8")
            args = Namespace(
                source_root=source_root,
                output_root=output_root,
                targets=("zh-CN", "en"),
                provider="anthropic",
                model=None,
                tag_model="gpt-5.4-mini",
                anthropic_model="haiku",
                anthropic_tag_model="sonnet",
                anthropic_bin="claude",
                anthropic_use_api_key=False,
                kimi_model="kimi-k2.5",
                kimi_tag_model=None,
                kimi_base_url="https://api.moonshot.ai/v1",
                kimi_cli_bin="kimi",
                kimi_cli_base_url="https://api.kimi.com/coding/v1",
                kimi_cli_model="kimi-for-coding",
                kimi_api_key_file=None,
                kimi_min_balance=0.10,
                kimi_recheck_minutes=30,
                both_providers_wait=True,
                limit=None,
                file=None,
                file_list=None,
                batch_size=30,
                dry_run=False,
                force=False,
                resume=True,
                tag_only=False,
                extract_tags=True,
                codex_bin="codex",
                timeout=30,
                workers=1,
                metrics_json=None,
            )
            calls = []

            def fake_multi(cues, targets, *, model, anthropic_bin, timeout, use_api_key):
                calls.append(("translate", model, tuple(targets), use_api_key))
                return {"zh-CN": {1: "你好"}, "en": {1: "Hello"}}

            def fake_tags(source_file, sampled_lines, *, model, anthropic_bin, timeout, use_api_key):
                calls.append(("tags", model, source_file.name, use_api_key))
                return {"tags_zh": ["问候"], "tags_en": ["greeting"]}

            with patch("translate_srts.shutil.which", return_value="/usr/local/bin/claude"):
                with patch("translate_srts.call_anthropic_translate_multi", side_effect=fake_multi):
                    with patch("translate_srts.call_anthropic_extract_tags", side_effect=fake_tags):
                        translate_srts.run(args)

            self.assertEqual(calls, [("translate", "haiku", ("zh-CN", "en"), False), ("tags", "sonnet", "sample.srt", False)])
            self.assertIn("你好", (output_root / "zh-CN" / "sample.srt").read_text(encoding="utf-8"))
            self.assertTrue((output_root / "metadata" / "sample.tags.json").exists())


class TagExtractionTests(unittest.TestCase):
    def test_filter_minor_coded_terms_blocks_unsafe_tags(self):
        tag_record = {
            "filename": "sample.srt",
            "paths": {"source": "/source/sample.srt", "zh_srt": "", "en_srt": ""},
            "tags": {
                "zh": ["教师", "少女", "制服"],
                "en": ["teacher", "schoolgirl"],
            },
            "facets": {
                "roles": ["教师", "teen"],
                "outfit": ["制服", "幼女"],
                "scenario": ["interview", "jk"],
                "setting": ["学校", "underage"],
                "relationship": [],
                "body_traits": ["child"],
                "mood_style": ["casual", "未成年"],
                "audio_style": ["breathing", "loli"],
                "dialogue_density": "medium",
            },
            "quality": {"tag_quality": "good", "warnings": []},
            "safety": {"blocked_minor_coded_terms": False},
        }

        filtered = translate_srts.filter_tag_record(tag_record)

        self.assertTrue(filtered["safety"]["blocked_minor_coded_terms"])
        self.assertIn("minor_coded_terms_removed", filtered["quality"]["warnings"])
        self.assertNotIn("少女", filtered["tags"]["zh"])
        self.assertNotIn("schoolgirl", filtered["tags"]["en"])
        self.assertNotIn("teen", filtered["facets"]["roles"])
        self.assertNotIn("幼女", filtered["facets"]["outfit"])
        self.assertNotIn("jk", filtered["facets"]["scenario"])
        self.assertNotIn("underage", filtered["facets"]["setting"])
        self.assertNotIn("child", filtered["facets"]["body_traits"])
        self.assertNotIn("未成年", filtered["facets"]["mood_style"])
        self.assertNotIn("loli", filtered["facets"]["audio_style"])

    def test_build_tag_prompt_rejects_debug_and_source_language_tags(self):
        prompt = translate_srts.build_tag_prompt(Path("hoks-192.srt"), ["おはよう", "あ、あ"])

        self.assertIn("Output only search metadata", prompt)
        self.assertIn("Do not output confidence", prompt)
        self.assertIn("evidence_ja", prompt)
        self.assertIn("raw subtitle lines", prompt)
        self.assertIn("Do not output sexualized minor-coded tags", prompt)
        self.assertIn("Tags must be Chinese and English", prompt)

    def test_build_tag_record_returns_nested_sidecar_shape_without_debug_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            source_root = Path(tmp) / "source"
            output_root = Path(tmp)
            source_file = source_root / "movies-6" / "hoks-192.srt"
            source_file.parent.mkdir(parents=True)
            source_file.write_text("", encoding="utf-8")
            tag_payload = {
                "tags_zh": ["护士"],
                "tags_en": ["nurse"],
                "setting": ["室内"],
                "roles": ["护士"],
                "relationship": [],
                "body_traits": [],
                "outfit": ["护士服"],
                "scenario": ["体检"],
                "mood_style": ["对白多"],
                "audio_style": ["对白为主"],
                "dialogue_density": "high",
                "tag_quality": "good",
                "warnings": [],
                "confidence": 0.9,
                "evidence_ja": ["看護師"],
                "blocked_minor_coded_terms": False,
            }

            record = translate_srts.build_tag_record(
                source_file=source_file,
                source_root=source_root,
                output_root=output_root,
                tag_payload=tag_payload,
            )

            self.assertNotIn("confidence", record)
            self.assertNotIn("evidence_ja", record)
            self.assertEqual(record["tags"]["zh"], ["护士"])
            self.assertEqual(record["tags"]["en"], ["nurse"])
            self.assertEqual(record["facets"]["outfit"], ["护士服"])
            self.assertEqual(record["facets"]["scenario"], ["体检"])
            self.assertEqual(record["quality"]["tag_quality"], "good")

    def test_build_tag_record_coerces_scalar_tag_fields_to_lists(self):
        with tempfile.TemporaryDirectory() as tmp:
            source_root = Path(tmp) / "source"
            output_root = Path(tmp)
            source_file = source_root / "sample.srt"
            source_root.mkdir()
            source_file.write_text("", encoding="utf-8")

            record = translate_srts.build_tag_record(
                source_file=source_file,
                source_root=source_root,
                output_root=output_root,
                tag_payload={
                    "tags_zh": "形象DVD",
                    "tags_en": ["image DVD"],
                    "relationship": "talent presentation",
                    "warnings": "minor_coded_terms_removed",
                },
            )

            self.assertEqual(record["tags"]["zh"], ["形象DVD"])
            self.assertEqual(record["facets"]["relationship"], ["talent presentation"])
            self.assertEqual(record["quality"]["warnings"], ["minor_coded_terms_removed"])

    def test_tag_sidecar_path_preserves_relative_directory_and_filename(self):
        with tempfile.TemporaryDirectory() as tmp:
            source_root = Path(tmp) / "source"
            output_root = Path(tmp)
            source_file = source_root / "movies-6" / "hoks-192.srt"

            path = translate_srts.tag_sidecar_path_for(source_file, source_root, output_root)

            self.assertEqual(path, output_root / "metadata" / "movies-6" / "hoks-192.tags.json")

    def test_write_tag_sidecar_and_rebuild_jsonl_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            source_root = Path(tmp) / "source"
            output_root = Path(tmp)
            source_file = source_root / "movies-6" / "hoks-192.srt"
            source_file.parent.mkdir(parents=True)
            source_file.write_text("", encoding="utf-8")
            record = {
                "filename": "hoks-192.srt",
                "paths": {"source": str(source_file), "zh_srt": "", "en_srt": ""},
                "tags": {"zh": ["问候"], "en": ["greeting"]},
                "facets": {
                    "setting": [],
                    "roles": [],
                    "relationship": [],
                    "body_traits": [],
                    "outfit": [],
                    "scenario": [],
                    "mood_style": ["轻松"],
                    "audio_style": ["对白为主"],
                    "dialogue_density": "low",
                },
                "quality": {"tag_quality": "low_information", "warnings": []},
                "safety": {"blocked_minor_coded_terms": False},
            }

            sidecar_path = translate_srts.write_tag_sidecar(output_root, source_root, source_file, record)
            jsonl_path = translate_srts.write_tag_index_from_sidecars(output_root)

            self.assertTrue(sidecar_path.exists())
            self.assertEqual(json.loads(sidecar_path.read_text(encoding="utf-8")), record)
            self.assertEqual(jsonl_path, output_root / "metadata" / "subtitle_tags.jsonl")
            self.assertFalse((output_root / "metadata" / "subtitle_tags.csv").exists())
            records = [json.loads(line) for line in jsonl_path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(records, [record])

    def test_run_writes_tag_sidecar_immediately_for_each_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            source_root = Path(tmp) / "source"
            output_root = Path(tmp) / "out"
            source_file = source_root / "movies" / "sample.srt"
            source_file.parent.mkdir(parents=True)
            source_file.write_text("1\n00:00:01,000 --> 00:00:02,000\nこんにちは\n\n", encoding="utf-8")

            def fake_tags(source_file, source_root, output_root, **_kwargs):
                return {
                    "filename": source_file.name,
                    "paths": {"source": str(source_file), "zh_srt": "", "en_srt": ""},
                    "tags": {"zh": ["问候"], "en": ["greeting"]},
                    "facets": {
                        "setting": [],
                        "roles": [],
                        "relationship": [],
                        "body_traits": [],
                        "outfit": [],
                        "scenario": [],
                        "mood_style": [],
                        "audio_style": [],
                        "dialogue_density": "low",
                    },
                    "quality": {"tag_quality": "good", "warnings": []},
                    "safety": {"blocked_minor_coded_terms": False},
                }

            args = Namespace(
                source_root=source_root,
                output_root=output_root,
                targets=("zh-CN", "en"),
                provider="codex",
                model=None,
                tag_model="gpt-5.4-mini",
                kimi_model="kimi-k2.5",
                kimi_tag_model=None,
                kimi_base_url="https://api.moonshot.ai/v1",
                kimi_api_key_file=None,
                kimi_min_balance=0.10,
                kimi_recheck_minutes=30,
                both_providers_wait=True,
                limit=None,
                file=None,
                batch_size=80,
                dry_run=False,
                force=False,
                resume=True,
                tag_only=True,
                extract_tags=True,
                codex_bin="codex",
                timeout=30,
            )

            with patch("translate_srts.process_tags_for_file", side_effect=fake_tags):
                translate_srts.run(args)

            sidecar = output_root / "metadata" / "movies" / "sample.tags.json"
            self.assertTrue(sidecar.exists())
            self.assertTrue((output_root / "metadata" / "subtitle_tags.jsonl").exists())

    def test_run_skips_existing_tag_sidecar_without_force(self):
        with tempfile.TemporaryDirectory() as tmp:
            source_root = Path(tmp) / "source"
            output_root = Path(tmp) / "out"
            source_file = source_root / "movies" / "sample.srt"
            source_file.parent.mkdir(parents=True)
            source_file.write_text("1\n00:00:01,000 --> 00:00:02,000\nこんにちは\n\n", encoding="utf-8")
            sidecar = output_root / "metadata" / "movies" / "sample.tags.json"
            sidecar.parent.mkdir(parents=True)
            sidecar.write_text(json.dumps({"filename": "sample.srt"}), encoding="utf-8")

            args = Namespace(
                source_root=source_root,
                output_root=output_root,
                targets=("zh-CN", "en"),
                provider="codex",
                model=None,
                tag_model="gpt-5.4-mini",
                kimi_model="kimi-k2.5",
                kimi_tag_model=None,
                kimi_base_url="https://api.moonshot.ai/v1",
                kimi_api_key_file=None,
                kimi_min_balance=0.10,
                kimi_recheck_minutes=30,
                both_providers_wait=True,
                limit=None,
                file=None,
                batch_size=80,
                dry_run=False,
                force=False,
                resume=True,
                tag_only=True,
                extract_tags=True,
                codex_bin="codex",
                timeout=30,
            )

            with patch("translate_srts.process_tags_for_file") as process_tags:
                translate_srts.run(args)

            process_tags.assert_not_called()


if __name__ == "__main__":
    unittest.main()
