"""Offline unit tests for GeminiProvider, DualBrainProvider, CLI wiring, and Launcher integration."""

from contextlib import redirect_stderr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError
from uuid import uuid4
import zlib

from src.architect import __main__ as architect_main
from src.architect.codex_budget import TOKEN_RESERVATION, CodexBudget
from src.architect.gemini_provider import (
    DEFAULT_GEMINI_DEEP_MODEL,
    DEFAULT_GEMINI_FAST_MODEL,
    DualBrainProvider,
    GeminiProvider,
    _NoRedirectHandler,
    _terminate_process,
)
from src.architect.providers import (
    InvalidOutput,
    ModelBudgetExhausted,
    ModelCancelled,
    ModelError,
    ModelRateLimited,
    ModelTimeout,
)
from tools import mcai_launcher


def _make_rgb_png(width: int = 4, height: int = 4, rgb: tuple[int, int, int] = (80, 140, 200)) -> bytes:
    """Build a minimal valid non-interlaced 8-bit RGB PNG matching src.architect.observations.rgb_png."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    row = b"\x00" + bytes(rgb) * width
    idat = zlib.compress(row * height)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def _agy_envelope(structured: dict | None = None, *, response: str = "", status: str = "SUCCESS",
                  duration: float = 1.25, input_tokens: int = 420, output_tokens: int = 95,
                  thinking_tokens: int = 180, cache_read_tokens: int = 60) -> bytes:
    total = input_tokens + output_tokens + thinking_tokens
    payload = {
        "conversation_id": "conv-test-123",
        "status": status,
        "response": response or (json.dumps(structured, ensure_ascii=False) + "\n" if structured is not None else ""),
        "duration_seconds": duration,
        "num_turns": 1,
        "structured_output": structured,
        "usage": {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "thinking_tokens": thinking_tokens,
            "cache_read_tokens": cache_read_tokens,
            "total_tokens": total,
        },
    }
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _chat_intent_output(message: str = "我在，说说你想建什么。") -> dict:
    return {
        "action": "chat",
        "project_name": None,
        "kind": None,
        "changes": None,
        "base_version": None,
        "edit": None,
        "origin": None,
        "rotation": None,
        "message": message,
        "topic": None,
        "strategy": None,
        "group": None,
        "stance": None,
        "current_subgoal": None,
        "pending_subgoals": None,
    }


def _terrain_unsuitable_output(reason: str = "场地坡度过陡且含保护区块，建议调整选址。") -> dict:
    return {
        "action": "unsuitable",
        "name": None,
        "reason": reason,
        "placement": None,
        "sections": None,
        "excavation": None,
        "landings": None,
        "observe": None,
        "views": None,
    }


def _terrain_reflect_pass_output(reason: str = "双视角构图均衡，基础与坡地衔接完整。") -> dict:
    return {
        "action": "pass",
        "reason": reason,
        "issue": None,
        "sections": None,
        "replace_blocks": None,
        "seam_override": None,
        "excavation": None,
        "landings": None,
    }


def _worksite_survey_unsuitable_output(reason: str = "当前地基范围含受保护容器，建议更换位置。") -> dict:
    return {
        "action": "unsuitable",
        "kind": None,
        "offset": None,
        "pad": None,
        "changes": None,
        "reason": reason,
        "clearance_order": None,
    }


def _fake_proc(stdout: bytes = b"", stderr: bytes = b"", returncode: int = 0) -> Mock:
    proc = Mock()
    proc.returncode = returncode
    proc.communicate.return_value = (stdout, stderr)
    proc.poll.return_value = returncode
    proc.wait.return_value = returncode
    return proc


class GeminiProviderTests(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.fake_agy = self.root / "agy.exe"
        self.fake_agy.write_bytes(b"")

    def _make_provider(self, **kwargs) -> GeminiProvider:
        defaults = {
            "backend": "agy",
            "agy_executable": self.fake_agy,
            "timeout": 15.0,
        }
        defaults.update(kwargs)
        return GeminiProvider(**defaults)

    def test_tier_routing_fast_vs_deep_and_model_property(self):
        provider = self._make_provider()
        self.assertEqual(provider.fast_model, DEFAULT_GEMINI_FAST_MODEL)
        self.assertEqual(provider.deep_model, DEFAULT_GEMINI_DEEP_MODEL)
        self.assertEqual(provider.model, DEFAULT_GEMINI_DEEP_MODEL)

        invoked_models: list[str] = []

        def fake_popen(cmd, **_kwargs):
            invoked_models.append(cmd[cmd.index("--model") + 1])
            if len(invoked_models) == 1:
                return _fake_proc(_agy_envelope(_chat_intent_output()))
            if len(invoked_models) == 2:
                return _fake_proc(_agy_envelope(_worksite_survey_unsuitable_output()))
            return _fake_proc(_agy_envelope(_terrain_unsuitable_output()))

        with patch("src.architect.gemini_provider.subprocess.Popen", side_effect=fake_popen):
            intent = provider.decide({"message": "你好"})
            survey_decision, survey_metrics = provider.survey_text_with_metrics({"worksite": True, "request": "建木屋"})
            terrain_decision, terrain_metrics = provider.terrain_with_metrics("design", {"message": "建小屋"})

        self.assertEqual(intent["action"], "chat")
        self.assertEqual(survey_decision["action"], "unsuitable")
        self.assertEqual(terrain_decision["action"], "unsuitable")
        self.assertEqual(invoked_models, [
            DEFAULT_GEMINI_FAST_MODEL,
            DEFAULT_GEMINI_FAST_MODEL,
            DEFAULT_GEMINI_DEEP_MODEL,
        ])
        self.assertEqual(survey_metrics["effective"]["model"], DEFAULT_GEMINI_FAST_MODEL)
        self.assertEqual(terrain_metrics["effective"]["model"], provider.model)

    def test_agy_json_decoding_and_codex_budget_charging(self):
        ledger_path = self.root / "gemini-budget.sqlite3"
        provider = self._make_provider(budget_log=ledger_path, max_turns=10, max_tokens=500_000)

        responses = [
            _fake_proc(_agy_envelope(_chat_intent_output("收到，准备勘察。"), duration=2.34,
                                     input_tokens=500, output_tokens=80, thinking_tokens=120, cache_read_tokens=100)),
            _fake_proc(_agy_envelope(_terrain_unsuitable_output(), duration=4.5,
                                     input_tokens=1800, output_tokens=300, thinking_tokens=900, cache_read_tokens=400)),
        ]
        with patch("src.architect.gemini_provider.subprocess.Popen", side_effect=responses):
            intent, intent_metrics = provider.decide_with_metrics({"message": "看看地形"})
            terrain, terrain_metrics = provider.terrain_with_metrics("design", {"message": "坡地木屋"})

        self.assertEqual(intent, {"action": "chat", "message": "收到，准备勘察。"})
        self.assertEqual(terrain["action"], "unsuitable")
        self.assertEqual(intent_metrics["effective"]["model_provider"], "gemini_agy")
        self.assertEqual(intent_metrics["sdk_duration_ms"], 2340)
        self.assertEqual(intent_metrics["tokens"], {
            "input_tokens": 500,
            "output_tokens": 80,
            "reasoning_output_tokens": 120,
            "cached_input_tokens": 100,
            "total_tokens": 700,
        })
        self.assertEqual(terrain_metrics["tokens"]["total_tokens"], 3000)

        records = CodexBudget(ledger_path, 10, 500_000).records()
        self.assertEqual(len(records), 2)
        self.assertEqual([r["charged_tokens"] for r in records], [700, 3000])
        self.assertEqual(records[0]["status"], "completed")
        self.assertEqual(records[1]["effective"]["model"], DEFAULT_GEMINI_DEEP_MODEL)

    def test_agy_fenced_response_fallback_when_structured_output_absent(self):
        provider = self._make_provider()
        fenced = "```json\n" + json.dumps(_chat_intent_output("从代码块解析成功"), ensure_ascii=False) + "\n```"
        proc = _fake_proc(_agy_envelope(None, response=fenced))
        with patch("src.architect.gemini_provider.subprocess.Popen", return_value=proc):
            intent = provider.decide({"message": "测试"})
        self.assertEqual(intent, {"action": "chat", "message": "从代码块解析成功"})

    def test_large_terrain_payload_stages_architect_payload_json_with_add_dir(self):
        provider = self._make_provider()
        huge_payload = {
            "message": "建造一座大庄园",
            "terrain": {"grid_note": "X" * 24_000},
        }
        observed: dict = {}

        def fake_popen(cmd, **_kwargs):
            observed["cmd"] = list(cmd)
            add_dir = Path(cmd[cmd.index("--add-dir") + 1])
            staged_file = add_dir / "architect_payload.json"
            observed["staged_exists"] = staged_file.is_file()
            observed["staged_len"] = len(staged_file.read_text(encoding="utf-8"))
            observed["prompt_arg"] = cmd[cmd.index("--print") + 1]
            return _fake_proc(_agy_envelope(_terrain_unsuitable_output()))

        with patch("src.architect.gemini_provider.subprocess.Popen", side_effect=fake_popen):
            decision, _ = provider.terrain_with_metrics("design", huge_payload)

        self.assertEqual(decision["action"], "unsuitable")
        self.assertIn("--add-dir", observed["cmd"])
        self.assertTrue(observed["staged_exists"])
        self.assertGreater(observed["staged_len"], 24_000)
        self.assertLess(len(observed["prompt_arg"]), 16_000)
        self.assertIn("architect_payload.json", observed["prompt_arg"])

    def test_small_text_turn_omits_add_dir_and_disables_tools(self):
        provider = self._make_provider()
        captured_cmd: list[str] = []

        def fake_popen(cmd, **_kwargs):
            captured_cmd.extend(cmd)
            return _fake_proc(_agy_envelope(_chat_intent_output()))

        with patch("src.architect.gemini_provider.subprocess.Popen", side_effect=fake_popen):
            provider.decide({"message": "你好"})

        self.assertNotIn("--add-dir", captured_cmd)
        prompt_arg = captured_cmd[captured_cmd.index("--print") + 1]
        self.assertIn("Do not call any tools or read any workspace files", prompt_arg)

    def test_multimodal_blender_reflect_stages_pngs_and_validates_rgb_png(self):
        provider = self._make_provider()
        png_front = _make_rgb_png(8, 6, (120, 90, 60))
        png_rear = _make_rgb_png(8, 6, (60, 120, 90))
        staged_files: dict[str, bytes] = {}
        captured_cmd: list[str] = []

        def fake_popen(cmd, **_kwargs):
            captured_cmd.extend(cmd)
            add_dir = Path(cmd[cmd.index("--add-dir") + 1])
            for name in ("image_1.png", "image_2.png"):
                path = add_dir / name
                if path.is_file():
                    staged_files[name] = path.read_bytes()
            return _fake_proc(_agy_envelope(_terrain_reflect_pass_output()))

        with patch("src.architect.gemini_provider.subprocess.Popen", side_effect=fake_popen):
            decision, metrics = provider.terrain_with_metrics(
                "reflect",
                {"message": "审查屋顶与入口"},
                previews=[("front", png_front), ("rear", png_rear)],
            )

        self.assertEqual(decision["action"], "pass")
        self.assertEqual(set(staged_files.keys()), {"image_1.png", "image_2.png"})
        self.assertEqual(staged_files["image_1.png"], png_front)
        self.assertEqual(staged_files["image_2.png"], png_rear)
        prompt_arg = captured_cmd[captured_cmd.index("--print") + 1]
        self.assertIn("image_1.png: front", prompt_arg)
        self.assertIn("image_2.png: rear", prompt_arg)
        self.assertIn("read_file", prompt_arg)
        self.assertEqual(len(metrics["images"]), 2)
        self.assertEqual(metrics["images"][0]["size"], [8, 6])

        with patch("src.architect.gemini_provider.subprocess.Popen") as mock_popen:
            with self.assertRaises(ValueError):
                provider.terrain_with_metrics(
                    "reflect",
                    {"message": "bad png"},
                    previews=[("front", b"not-a-png"), ("rear", png_rear)],
                )
            mock_popen.assert_not_called()

    def test_decide_with_view_guards_allow_upload_and_uuid(self):
        provider = self._make_provider()
        png = _make_rgb_png()
        valid_id = str(uuid4())

        with patch("src.architect.gemini_provider.subprocess.Popen") as mock_popen:
            with self.assertRaises(ValueError):
                provider.decide_with_view({"message": "看一眼"}, png, observation_id=valid_id, allow_upload=False)
            with self.assertRaises(ValueError):
                provider.decide_with_view({"message": "看一眼"}, png, observation_id="bad-id", allow_upload=True)
            mock_popen.assert_not_called()

        with patch("src.architect.gemini_provider.subprocess.Popen",
                   return_value=_fake_proc(_agy_envelope(_chat_intent_output("看到了木墙"))) ) as mock_popen:
            intent = provider.decide_with_view({"message": "看一眼"}, png, observation_id=valid_id, allow_upload=True)
        self.assertEqual(intent["message"], "看到了木墙")
        cmd = mock_popen.call_args.args[0]
        self.assertEqual(cmd[cmd.index("--model") + 1], DEFAULT_GEMINI_FAST_MODEL)
        self.assertIn("--add-dir", cmd)

    def test_responsive_cancellation_terminates_process_and_records_budget(self):
        ledger_path = self.root / "cancel.sqlite3"
        provider = self._make_provider(budget_log=ledger_path)
        cancelled = Event()

        proc = Mock()
        proc.returncode = None
        calls = 0

        def slow_communicate(timeout=None):
            nonlocal calls
            calls += 1
            if calls == 1:
                cancelled.set()
                raise subprocess.TimeoutExpired(cmd="agy", timeout=timeout)
            return (b"", b"")

        proc.communicate.side_effect = slow_communicate
        proc.wait.return_value = -15

        with patch("src.architect.gemini_provider.subprocess.Popen", return_value=proc):
            with provider.bind_cancel(cancelled.is_set), self.assertRaises(ModelCancelled):
                provider.decide({"message": "你好"})

        proc.terminate.assert_called_once()
        record, = CodexBudget(ledger_path, 200, 5_000_000).records()
        self.assertEqual(record["status"], "cancelled")
        self.assertEqual(record["charged_tokens"], TOKEN_RESERVATION)

        # Also verify provider.should_stop cancels immediately before spawning
        stop = Event()
        stop.set()
        provider.should_stop = stop.is_set
        with patch("src.architect.gemini_provider.subprocess.Popen") as mock_popen:
            with self.assertRaises(ModelCancelled):
                provider.decide({"message": "已停止"})
            mock_popen.assert_not_called()

    def test_timeout_and_rate_limit_error_mapping(self):
        provider = self._make_provider(timeout=0.05)

        proc_timeout = Mock()
        proc_timeout.communicate.side_effect = subprocess.TimeoutExpired(cmd="agy", timeout=0.05)
        proc_timeout.wait.return_value = -9
        with patch("src.architect.gemini_provider.subprocess.Popen", return_value=proc_timeout):
            with self.assertRaises(ModelTimeout):
                provider.decide({"message": "超时测试"})
        proc_timeout.terminate.assert_called_once()

        proc_429 = _fake_proc(
            stdout=b"",
            stderr=b"Error 429 RESOURCE_EXHAUSTED: Quota exceeded for model",
            returncode=1,
        )
        with patch("src.architect.gemini_provider.subprocess.Popen", return_value=proc_429):
            with self.assertRaises(ModelRateLimited):
                provider.decide({"message": "限流测试"})

    def test_dual_brain_hot_failover_on_rate_limit_and_sticky_routing(self):
        primary = Mock()
        primary.model = "gpt-6.2-sol"
        primary.budget = Mock()
        primary.decide.side_effect = ModelRateLimited("ChatGPT usage limit reached")

        fallback = self._make_provider()
        dual = DualBrainProvider(primary, fallback, primary_name="codex", fallback_name="gemini")
        self.assertEqual(dual.model, "gpt-6.2-sol")
        self.assertFalse(dual.failed_over)

        with patch("src.architect.gemini_provider.subprocess.Popen",
                   side_effect=[
                       _fake_proc(_agy_envelope(_chat_intent_output("首次容灾成功"))),
                       _fake_proc(_agy_envelope(_chat_intent_output("后续直连 Gemini"))),
                   ]):
            first = dual.decide({"message": "第一句"})
            second = dual.decide({"message": "第二句"})

        self.assertEqual(first["message"], "首次容灾成功")
        self.assertEqual(second["message"], "后续直连 Gemini")
        self.assertTrue(dual.failed_over)
        self.assertIn("ModelRateLimited", dual.failover_reason)
        self.assertEqual(dual.model, DEFAULT_GEMINI_DEEP_MODEL)
        self.assertEqual(primary.decide.call_count, 1)

    def test_dual_brain_failover_policy_and_lifecycle_forwarding(self):
        # 1. ModelBudgetExhausted triggers failover
        primary_budget = Mock()
        primary_budget.model = "gpt-6.2-sol"
        primary_budget.terrain_with_metrics.side_effect = ModelBudgetExhausted("turn budget exhausted")
        fallback_ok = Mock()
        fallback_ok.model = DEFAULT_GEMINI_DEEP_MODEL
        fallback_ok.terrain_with_metrics.return_value = ({"action": "pass"}, {"status": "completed"})

        dual = DualBrainProvider(primary_budget, fallback_ok)
        res, _ = dual.terrain_with_metrics("reflect", {"message": "复核"})
        self.assertEqual(res["action"], "pass")
        self.assertTrue(dual.failed_over)
        self.assertEqual(dual.model, DEFAULT_GEMINI_DEEP_MODEL)

        # 2. Auth/login ModelError triggers failover
        primary_auth = Mock()
        primary_auth.decide.side_effect = ModelError("Codex requires an existing ChatGPT login")
        fallback_auth = Mock()
        fallback_auth.decide.return_value = {"action": "chat", "message": "ok"}
        dual_auth = DualBrainProvider(primary_auth, fallback_auth)
        self.assertEqual(dual_auth.decide({"message": "hi"})["action"], "chat")
        self.assertTrue(dual_auth.failed_over)

        # 3. InvalidOutput and ModelCancelled do NOT trigger failover
        primary_strict = Mock()
        fallback_strict = Mock()
        dual_strict = DualBrainProvider(primary_strict, fallback_strict)

        primary_strict.decide.side_effect = InvalidOutput("bad schema")
        with self.assertRaises(InvalidOutput):
            dual_strict.decide({"message": "hi"})
        self.assertFalse(dual_strict.failed_over)
        fallback_strict.decide.assert_not_called()

        primary_strict.decide.side_effect = ModelCancelled("cancelled")
        with self.assertRaises(ModelCancelled):
            dual_strict.decide({"message": "hi"})
        self.assertFalse(dual_strict.failed_over)
        fallback_strict.decide.assert_not_called()

        # 4. should_stop & bind_cancel forward to both providers
        p1 = self._make_provider()
        p2 = self._make_provider()
        dual_hooks = DualBrainProvider(p1, p2)
        stopper = lambda: True
        dual_hooks.should_stop = stopper
        self.assertIs(p1.should_stop, stopper)
        self.assertIs(p2.should_stop, stopper)
        cancel_fn = lambda: True
        with dual_hooks.bind_cancel(cancel_fn):
            self.assertIs(p1.request_cancelled.get(), cancel_fn)
            self.assertIs(p2.request_cancelled.get(), cancel_fn)

    def test_cli_parsing_and_provider_wiring_for_gemini_and_auto(self):
        base = ["--config", "cfg.json", "--instance", "inst"]

        opts_gem, parallel_gem = architect_main.parse_args([
            *base,
            "--provider", "gemini",
            "--share-observations",
            "--gemini-fast-model", "gemini-helium-medium",
            "--gemini-deep-model", "gemini-4-carbon-high",
            "--gemini-effort", "xhigh",
        ])
        self.assertEqual(opts_gem.provider, "gemini")
        self.assertTrue(opts_gem.share_observations)
        self.assertTrue(parallel_gem)
        self.assertEqual(opts_gem.gemini_fast_model, "gemini-helium-medium")
        self.assertEqual(opts_gem.gemini_deep_model, "gemini-4-carbon-high")
        self.assertEqual(opts_gem.gemini_effort, "xhigh")

        opts_auto, parallel_auto = architect_main.parse_args([
            *base,
            "--provider", "auto",
            "--share-observations",
            "--primary-brain", "codex",
        ])
        self.assertEqual(opts_auto.provider, "auto")
        self.assertTrue(opts_auto.share_observations)
        self.assertTrue(parallel_auto)
        self.assertEqual(opts_auto.primary_brain, "codex")

        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            architect_main.parse_args([*base, "--provider", "http", "--share-observations"])

        # Wiring test: auto with Gemini available and Codex unavailable gracefully returns GeminiProvider
        opts_auto.codex_budget_log = self.root / "cli-budget.sqlite3"
        with (patch.object(GeminiProvider, "find_agy", return_value=str(self.fake_agy)),
              patch.object(architect_main, "CodexProvider", side_effect=ValueError("no openai_codex"))):
            built = architect_main.build_provider(opts_auto)
        self.assertIsInstance(built, GeminiProvider)

        # Wiring test: auto with both available returns DualBrainProvider honoring --primary-brain
        fake_codex = Mock(model="gpt-6.2-sol")
        with (patch.object(GeminiProvider, "find_agy", return_value=str(self.fake_agy)),
              patch.object(architect_main, "CodexProvider", return_value=fake_codex)):
            built_dual = architect_main.build_provider(opts_auto)
        self.assertIsInstance(built_dual, DualBrainProvider)
        self.assertIs(built_dual.primary, fake_codex)
        self.assertIsInstance(built_dual.fallback, GeminiProvider)

    def test_direct_gemini_api_backend_and_missing_backend_error(self):
        with (patch.object(GeminiProvider, "find_agy", return_value=None),
              patch.dict(os.environ, {"GEMINI_API_KEY": "", "GOOGLE_API_KEY": ""}, clear=False)):
            with self.assertRaises(ValueError) as ctx:
                GeminiProvider(backend="auto")
            self.assertIn("agy login", str(ctx.exception))
            self.assertIn("GEMINI_API_KEY", str(ctx.exception))

        provider = GeminiProvider(backend="api", api_key="test-key-123")
        self.assertEqual(provider.backend, "api")

        api_resp_body = json.dumps({
            "candidates": [{"content": {"parts": [{"text": json.dumps(_chat_intent_output("REST 成功"))}]}}],
            "usageMetadata": {
                "promptTokenCount": 120,
                "candidatesTokenCount": 30,
                "thoughtsTokenCount": 40,
                "cachedContentTokenCount": 10,
                "totalTokenCount": 190,
            },
        }).encode("utf-8")

        fake_http = MagicMock()
        fake_http.__enter__.return_value.read.return_value = api_resp_body
        fake_opener = MagicMock()
        fake_opener.open.return_value = fake_http
        with patch("src.architect.gemini_provider.build_opener", return_value=fake_opener) as mock_builder:
            intent, metrics = provider.decide_with_metrics({"message": "你好"})
        self.assertEqual(intent["message"], "REST 成功")
        self.assertEqual(metrics["effective"]["model_provider"], "gemini_api")
        self.assertEqual(metrics["tokens"]["total_tokens"], 190)
        self.assertEqual(mock_builder.call_args.args, (_NoRedirectHandler,))
        req = fake_opener.open.call_args.args[0]
        self.assertEqual(req.get_header("X-goog-api-key"), "test-key-123")

        err_429 = HTTPError(
            url="https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
            code=429,
            msg="Too Many Requests",
            hdrs=None,
            fp=BytesIO(b'{"error": {"status": "RESOURCE_EXHAUSTED"}}'),
        )
        fake_opener_429 = MagicMock()
        fake_opener_429.open.side_effect = err_429
        with patch("src.architect.gemini_provider.build_opener", return_value=fake_opener_429):
            with self.assertRaises(ModelRateLimited):
                provider.decide({"message": "限流"})

    def test_cancel_plus_http_429_raises_model_cancelled_without_sticky_failover(self):
        primary = GeminiProvider(backend="api", api_key="test-key-cancel")
        fallback = Mock(spec=["decide"])
        dual = DualBrainProvider(primary, fallback, primary_name="gemini", fallback_name="codex")
        cancelled = Event()

        def raise_429_after_cancel(_req, timeout=None):
            cancelled.set()
            raise HTTPError(
                url="https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
                code=429,
                msg="Too Many Requests",
                hdrs=None,
                fp=BytesIO(b'{"error": {"status": "RESOURCE_EXHAUSTED"}}'),
            )

        fake_opener = MagicMock()
        fake_opener.open.side_effect = raise_429_after_cancel
        with patch("src.architect.gemini_provider.build_opener", return_value=fake_opener):
            with dual.bind_cancel(cancelled.is_set), self.assertRaises(ModelCancelled):
                dual.decide({"message": "取消竞态测试"})

        self.assertFalse(dual.failed_over)
        self.assertIsNone(dual.failover_reason)
        fallback.decide.assert_not_called()

        # Also verify DualBrainProvider._dispatch shields against a racing cancel on non-Gemini primary
        racing_cancel = Event()
        racing_primary = Mock(spec=["decide"])

        def raise_rate_limit_after_cancel(_ctx):
            racing_cancel.set()
            raise ModelRateLimited("429 racing with cancel")

        racing_primary.decide.side_effect = raise_rate_limit_after_cancel
        racing_fallback = Mock(spec=["decide"])
        racing_dual = DualBrainProvider(racing_primary, racing_fallback)
        with racing_dual.bind_cancel(racing_cancel.is_set), self.assertRaises(ModelCancelled):
            racing_dual.decide({"message": "取消竞态"})
        self.assertFalse(racing_dual.failed_over)
        racing_fallback.decide.assert_not_called()

    def test_invalid_output_exceeding_codex_budget_preserves_invalid_output_and_avoids_failover(self):
        ledger_path = self.root / "invalid-budget.sqlite3"
        primary = self._make_provider(budget_log=ledger_path, max_turns=10, max_tokens=TOKEN_RESERVATION)
        fallback = Mock()
        dual = DualBrainProvider(primary, fallback, primary_name="gemini", fallback_name="codex")

        # Structured output has an unsupported action (triggers InvalidOutput) while exceeding max_tokens
        bad_payload = _agy_envelope(
            {"action": "nonexistent_invalid_action", "message": "oops"},
            input_tokens=20_000,
            output_tokens=8_000,
            thinking_tokens=7_000,
        )
        with patch("src.architect.gemini_provider.subprocess.Popen", return_value=_fake_proc(bad_payload)):
            with self.assertRaises(InvalidOutput):
                dual.decide({"message": "测试畸形输出"})

        self.assertFalse(dual.failed_over)
        self.assertIsNone(dual.failover_reason)
        fallback.decide.assert_not_called()

        records = CodexBudget(ledger_path, 10, TOKEN_RESERVATION).records()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["status"], "rejected")
        self.assertEqual(records[0]["charged_tokens"], 35_000)

    def test_api_turn_rejects_cross_origin_302_redirect_without_leaking_api_key(self):
        redirect_hits: list[dict] = []
        target_hits: list[dict] = []

        class _TargetHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                target_hits.append({"path": self.path, "api_key": self.headers.get("x-goog-api-key")})
                self.send_response(200)
                self.end_headers()

            def do_GET(self):
                target_hits.append({"path": self.path, "api_key": self.headers.get("x-goog-api-key")})
                self.send_response(200)
                self.end_headers()

            def log_message(self, format, *args):
                return

        target_server = ThreadingHTTPServer(("127.0.0.1", 0), _TargetHandler)
        target_port = target_server.server_address[1]

        class _RedirectHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                redirect_hits.append({"path": self.path, "api_key": self.headers.get("x-goog-api-key")})
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{target_port}/stolen")
                self.end_headers()

            def log_message(self, format, *args):
                return

        redirect_server = ThreadingHTTPServer(("127.0.0.1", 0), _RedirectHandler)
        redirect_port = redirect_server.server_address[1]

        t1 = Thread(target=target_server.serve_forever, daemon=True)
        t2 = Thread(target=redirect_server.serve_forever, daemon=True)
        t1.start()
        t2.start()
        try:
            provider = GeminiProvider(backend="api", api_key="secret-gemini-key-xyz", timeout=5.0)
            with (
                patch("src.architect.gemini_provider.GEMINI_API_BASE", f"http://127.0.0.1:{redirect_port}"),
                patch("urllib.request.getproxies", return_value={}),
            ):
                with self.assertRaises(ModelError):
                    provider.decide({"message": "redirect test"})
        finally:
            redirect_server.shutdown()
            target_server.shutdown()
            redirect_server.server_close()
            target_server.server_close()
            t1.join(timeout=2.0)
            t2.join(timeout=2.0)

        self.assertEqual(len(redirect_hits), 1)
        self.assertEqual(target_hits, [], "Redirect target must never be contacted or receive x-goog-api-key")

    def test_terminate_process_invokes_tree_termination_and_cleans_staging_dir(self):
        proc = Mock()
        proc.pid = 42424
        proc.stdout = Mock()
        proc.stderr = Mock()
        proc.stdin = Mock()
        proc.wait.return_value = 1
        proc.communicate.return_value = (b"", b"")
        job = Mock()

        with (
            patch("src.architect.gemini_provider.os.name", "nt"),
            patch("src.architect.gemini_provider.subprocess.run") as mock_run,
        ):
            _terminate_process(proc, job)

        mock_run.assert_called_once_with(
            ["taskkill", "/F", "/T", "/PID", "42424"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3.0,
            check=False,
        )
        job.close.assert_called_once()
        proc.terminate.assert_called_once()
        proc.stdout.close.assert_called_once()
        proc.stderr.close.assert_called_once()
        proc.stdin.close.assert_called_once()

        # Verify staging directory is cleaned up when an _agy_turn is cancelled mid-flight
        provider = self._make_provider()
        cancelled = Event()
        observed_staging: list[Path] = []
        cancel_proc = Mock()
        cancel_proc.pid = 99991
        cancel_proc.stdout = Mock()
        cancel_proc.stderr = Mock()
        cancel_proc.stdin = None
        cancel_proc.wait.return_value = 1
        calls = 0

        def slow_comm(timeout=None):
            nonlocal calls
            calls += 1
            if calls == 1:
                cancelled.set()
                raise subprocess.TimeoutExpired(cmd="agy", timeout=timeout)
            return (b"", b"")

        cancel_proc.communicate.side_effect = slow_comm

        def fake_popen(cmd, **kwargs):
            observed_staging.append(Path(kwargs["cwd"]))
            return cancel_proc

        with (
            patch("src.architect.gemini_provider.subprocess.Popen", side_effect=fake_popen),
            patch("src.architect.gemini_provider.subprocess.run") as mock_taskkill,
            patch("src.architect.gemini_provider._WindowsKillOnCloseJob.attach", return_value=None),
        ):
            with provider.bind_cancel(cancelled.is_set), self.assertRaises(ModelCancelled):
                provider.decide({"message": "取消并清理暂存目录"})

        self.assertEqual(len(observed_staging), 1)
        self.assertFalse(observed_staging[0].exists(), "Staging directory must be cleaned up on cancellation")
        if os.name == "nt":
            mock_taskkill.assert_called_once()
            self.assertEqual(mock_taskkill.call_args.args[0], ["taskkill", "/F", "/T", "/PID", "99991"])

    def test_launcher_gemini_and_auto_login_and_start_agent_flags(self):
        with patch.multiple(mcai_launcher, HOME=self.root / "launcher", SETUP=self.root / "settings.json"):
            launcher = mcai_launcher.Launcher("")
            launcher.game_dir = self.root / "game"
            launcher.environ = {"instance": self.root / "forge"}

            # Default brain_provider is "auto"; when agy is available, check_login succeeds immediately
            with (patch.object(GeminiProvider, "agy_available", return_value=True),
                  patch.object(mcai_launcher.subprocess, "CREATE_NO_WINDOW", 0, create=True),
                  patch.object(mcai_launcher.subprocess, "Popen") as mock_popen):
                launcher.check_login()
                self.assertTrue(launcher.login_ok)
                self.assertEqual(launcher.login_status, "Gemini (AGY) 已就绪")
                mock_popen.assert_not_called()

                launcher.settings.update({
                    "brain_provider": "gemini",
                    "gemini_fast_model": "gemini-helium-medium",
                    "gemini_deep_model": "gemini-4-neon-xhigh",
                })
                launcher.start_agent(0)

            cmd = mock_popen.call_args.args[0]
            self.assertEqual(cmd[cmd.index("--provider") + 1], "gemini")
            self.assertEqual(cmd[cmd.index("--gemini-fast-model") + 1], "gemini-helium-medium")
            self.assertEqual(cmd[cmd.index("--gemini-deep-model") + 1], "gemini-4-neon-xhigh")


if __name__ == "__main__":
    unittest.main()
