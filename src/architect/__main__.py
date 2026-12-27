"""Run the standalone Minecraft Architect service."""

from argparse import ArgumentParser, BooleanOptionalAction
import os
from pathlib import Path
import sys

from src.architect.codex_budget import DEFAULT_MAX_TOKENS, DEFAULT_MAX_TURNS, task_budget_log
from src.architect.codex_provider import DEFAULT_EFFORT, DEFAULT_MODEL, REASONING_EFFORTS, CodexProvider
from src.architect.gemini_provider import (
    DEFAULT_GEMINI_DEEP_MODEL,
    DEFAULT_GEMINI_EFFORT,
    DEFAULT_GEMINI_FAST_MODEL,
    GEMINI_EFFORTS,
    DualBrainProvider,
    GeminiProvider,
)
from src.architect.providers import FixtureProvider, HttpProvider
from src.architect.runtime import ArchitectClient, Runtime, SessionStore
from src.assets.projects import ProjectLibrary

ROOT = Path(__file__).resolve().parents[2]
PROVIDERS = ("http", "fixture", "codex", "gemini", "auto")
OBSERVATION_PROVIDERS = ("codex", "gemini", "auto")


def build_parser() -> ArgumentParser:
    default_primary = os.environ.get("MC_AI_BUILDER_PRIMARY_BRAIN", "gemini").strip().lower() or "gemini"
    if default_primary not in ("gemini", "codex"):
        default_primary = "gemini"
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True, help="Scoped Architect loopback configuration")
    parser.add_argument("--instance", type=Path, required=True, help="PCL instance for local Minecraft assets")
    parser.add_argument("--blender", type=Path, default=ROOT / "tools/blender/blender.exe")
    parser.add_argument("--project-root", type=Path, default=ROOT, help="workspace containing projects/ and previews/")
    parser.add_argument("--stop-file", type=Path, help="Exit gracefully when this local launcher marker appears")
    parser.add_argument("--provider", choices=PROVIDERS, default="http")
    parser.add_argument("--timeout", type=float, default=15.0, help="Model connection and response timeout")
    parser.add_argument("--codex-model", default=DEFAULT_MODEL, help="Model for the Codex provider")
    parser.add_argument("--codex-effort", choices=REASONING_EFFORTS, default=DEFAULT_EFFORT)
    parser.add_argument("--codex-budget-log", type=Path, help="Persistent SQLite ledger for this Codex task")
    parser.add_argument("--codex-max-tokens", type=int, default=DEFAULT_MAX_TOKENS, help="Token limit for the Codex budget ledger")
    parser.add_argument("--codex-max-turns", type=int, default=DEFAULT_MAX_TURNS, help="Maximum Codex turns per task ledger")
    parser.add_argument("--gemini-fast-model", default=DEFAULT_GEMINI_FAST_MODEL, help="Fast-tier model for Gemini provider")
    parser.add_argument("--gemini-deep-model", default=DEFAULT_GEMINI_DEEP_MODEL, help="Deep-tier model for Gemini terrain/visual turns")
    parser.add_argument("--gemini-effort", choices=GEMINI_EFFORTS, default=DEFAULT_GEMINI_EFFORT, help="Reasoning effort for Gemini provider")
    parser.add_argument("--primary-brain", choices=("gemini", "codex"), default=default_primary,
                        help="Primary model brain when --provider auto is selected")
    parser.add_argument("--share-observations", action="store_true",
                        help="Permit explicit NPC surveys and supervised builds to send their local images to the model provider")
    parser.add_argument("--planning", action=BooleanOptionalAction, default=None,
                        help="Enable background work decisions for approved jobs (default for real providers)")
    return parser


def parse_args(argv=None):
    parser = build_parser()
    options = parser.parse_args(argv)
    parallel = options.provider != "fixture" if options.planning is None else options.planning
    if options.share_observations and options.provider not in OBSERVATION_PROVIDERS:
        parser.error("--share-observations requires the Codex, Gemini, or Auto provider")
    if parallel and options.provider == "fixture":
        parser.error("--planning requires a real model provider")
    return options, parallel


def build_provider(options):
    if options.provider == "http":
        return HttpProvider.from_environment(options.timeout)
    if options.provider == "codex":
        ledger = options.codex_budget_log or task_budget_log(ROOT / ".cache" / "m5-launcher")
        return CodexProvider(
            model=options.codex_model,
            effort=options.codex_effort,
            timeout=options.timeout,
            max_turns=options.codex_max_turns,
            budget_log=ledger,
            max_tokens=options.codex_max_tokens,
        )
    if options.provider == "gemini":
        ledger = options.codex_budget_log or task_budget_log(ROOT / ".cache" / "m5-launcher")
        return GeminiProvider(
            fast_model=options.gemini_fast_model,
            deep_model=options.gemini_deep_model,
            effort=options.gemini_effort,
            timeout=options.timeout,
            max_turns=options.codex_max_turns,
            budget_log=ledger,
            max_tokens=options.codex_max_tokens,
        )
    if options.provider == "auto":
        ledger = options.codex_budget_log or task_budget_log(ROOT / ".cache" / "m5-launcher")
        fallback_ledger = ledger.with_name(f"{ledger.stem}-fallback{ledger.suffix}")
        primary_is_gemini = options.primary_brain == "gemini"
        gemini_ledger = ledger if primary_is_gemini else fallback_ledger
        codex_ledger = fallback_ledger if primary_is_gemini else ledger

        gemini = None
        gemini_error = None
        try:
            gemini = GeminiProvider(
                fast_model=options.gemini_fast_model,
                deep_model=options.gemini_deep_model,
                effort=options.gemini_effort,
                timeout=options.timeout,
                max_turns=options.codex_max_turns,
                budget_log=gemini_ledger,
                max_tokens=options.codex_max_tokens,
            )
        except ValueError as error:
            gemini_error = error

        codex = None
        codex_error = None
        try:
            codex = CodexProvider(
                model=options.codex_model,
                effort=options.codex_effort,
                timeout=options.timeout,
                max_turns=options.codex_max_turns,
                budget_log=codex_ledger,
                max_tokens=options.codex_max_tokens,
            )
        except ValueError as error:
            codex_error = error

        if gemini is not None and codex is not None:
            if primary_is_gemini:
                return DualBrainProvider(gemini, codex, primary_name="gemini", fallback_name="codex")
            return DualBrainProvider(codex, gemini, primary_name="codex", fallback_name="gemini")
        if gemini is not None:
            return gemini
        if codex is not None:
            return codex
        raise ValueError(f"Auto provider unavailable: Gemini ({gemini_error}); Codex ({codex_error})")
    return FixtureProvider()


def main(argv=None):
    options, parallel = parse_args(argv)
    try:
        config = options.config.resolve(strict=True)
        client = ArchitectClient(config)
        provider = build_provider(options)
        storage = SessionStore(config.parent.parent / "architect-previews")
        blender = options.blender.resolve() if options.blender.is_file() else None
        runtime = Runtime(client, provider, storage, options.instance.resolve(strict=True),
                          blender, projects=ProjectLibrary(options.project_root),
                          share_observations=options.share_observations,
                          parallel_planning=parallel)
        print(f"Architect runtime ready ({options.provider})", flush=True)
        runtime.run(options.stop_file.is_file if options.stop_file else lambda: False)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, KeyError) as error:
        print(f"Architect startup: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
