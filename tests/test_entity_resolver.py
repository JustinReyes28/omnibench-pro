"""Unit tests for Phase 2 3-Tier Entity Resolution and Pareto / Percentile math."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from scripts.transform.build_dataset import build_unified_dataset
from scripts.transform.entity_resolver import (
    ALIASES_PATH,
    EntityResolver,
    _infer_effort_and_mode,
    _infer_provider,
    format_display_name,
    model_family_key,
    normalize_slug,
)
from scripts.transform.normalizer import (
    compute_capability_score,
    compute_weighted_composite,
    mark_pareto_frontier,
)


class TestEntityResolverAndNormalizer(unittest.TestCase):
    def setUp(self) -> None:
        self.resolver = EntityResolver()

    def test_tier1_exact_alias_resolution(self) -> None:
        cid1, tier1, _ = self.resolver.resolve("artificial_analysis", "Claude Opus 5.5 (Reasoning)")
        cid2, tier2, _ = self.resolver.resolve("arena", "anthropic-claude-opus-5-5-202610")
        cid3, tier3, _ = self.resolver.resolve("vals", "Claude Opus 5.5 (Max)")
        cid_high, tier_high, meta_high = self.resolver.resolve("vals", "Claude Opus 5.5 (High)")
        self.assertEqual(cid1, "anthropic-claude-opus-5-5")
        self.assertEqual(cid2, "anthropic-claude-opus-5-5")
        self.assertEqual(cid3, "anthropic-claude-opus-5-5")
        self.assertEqual(cid_high, "anthropic-claude-opus-5-5-high")
        self.assertEqual(meta_high["thinking_effort"], "high")
        self.assertEqual(tier1, "tier1_exact")

    def test_tier2_normalized_slug_resolution(self) -> None:
        slug = normalize_slug("openai/GPT-5.6-Sol (Thinking)-20261015")
        self.assertEqual(slug, "gpt-5-6-sol")
        cid, tier, _ = self.resolver.resolve("arena", "openai/GPT-5.6-Sol (Thinking)-20261015")
        self.assertEqual(cid, "openai-gpt-5-6-sol")
        self.assertIn("tier2", tier)

    def test_tier3_unmatched_quarantine(self) -> None:
        cid, tier, _ = self.resolver.resolve("arena", "mystery-omega-99b-20261028", "MysteryOrg")
        self.assertEqual(tier, "tier3_quarantine")
        self.assertTrue(cid.startswith("unmatched-"))
        self.assertEqual(len(self.resolver.unmatched_queue), 1)

    def test_version_and_effort_signature_prevents_fuzzy_collision(self) -> None:
        cid_fable, _, _ = self.resolver.resolve("artificial_analysis", "Claude Fable 5.2 (Max)")
        cid_fable_xh, _, _ = self.resolver.resolve("epoch", "anthropic-claude-fable-5-2-xhigh")
        cid_inkling2, _, _ = self.resolver.resolve("vals", "Inkling 2 Small")
        self.assertEqual(cid_fable, "anthropic-claude-fable-5-2-max")
        self.assertEqual(cid_fable_xh, "anthropic-claude-fable-5-2-xhigh")
        self.assertEqual(cid_inkling2, "thinking-machines-inkling-2-small")

        cid_future_inkling, tier_i3, meta_i3 = self.resolver.resolve("vals", "Inkling 3 Small")
        self.assertEqual(tier_i3, "tier3_quarantine")
        self.assertEqual(cid_future_inkling, "unmatched-inkling-3-small")
        self.assertEqual(meta_i3["provider"], "Thinking Machines")

        cid_future_fable, tier_f53, meta_f53 = self.resolver.resolve("arena", "Claude Fable 5.3 (Max)")
        self.assertEqual(tier_f53, "tier3_quarantine")
        self.assertEqual(cid_future_fable, "unmatched-claude-fable-5-3-max")
        self.assertEqual(meta_f53["provider"], "Anthropic")
        self.assertEqual(meta_f53["thinking_effort"], "max")

        auto_cid_1, auto_tier_1, _ = self.resolver.resolve(
            "artificial_analysis", "Claude Fable 5.4 (Max)", "Anthropic", auto_promote=True
        )
        auto_cid_2, auto_tier_2, _ = self.resolver.resolve(
            "vals", "Claude Fable 5.4 (Max)", "Unknown", auto_promote=True
        )
        self.assertEqual(auto_cid_1, "anthropic-claude-fable-5-4-max")
        self.assertEqual(auto_tier_1, "tier2_auto_promoted")
        self.assertEqual(auto_cid_2, "anthropic-claude-fable-5-4-max")
        self.assertEqual(auto_tier_2, "tier2_normalized")

    def test_non_reasoning_and_series_name_effort_inference(self) -> None:
        self.assertEqual(_infer_effort_and_mode("DeepSeek V4.1 Flash 1017 (non-reasoning)"), ("standard", "non_reasoning"))
        self.assertEqual(_infer_effort_and_mode("Mistral Medium 3.5"), ("standard", "standard"))
        self.assertEqual(_infer_effort_and_mode("Mistral Medium 3.5 (high)"), ("high", "reasoning"))
        self.assertEqual(_infer_effort_and_mode("Gemini 4 Hydrogen (xhigh)"), ("xhigh", "reasoning"))

    def test_dynamic_release_date_sibling_and_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            aliases_copy = Path(tmpdir) / "model_aliases.json"
            shutil.copy2(ALIASES_PATH, aliases_copy)
            res = EntityResolver(aliases_path=aliases_copy)

            _, _, meta_m = res.resolve(
                "artificial_analysis", "Mistral Large 4 (medium)", "Mistral", auto_promote=True, default_release_date="2026-12-01"
            )
            self.assertEqual(meta_m["provider"], "Mistral AI")
            self.assertEqual(meta_m["release_date"], "2026-10-02")

            _, _, meta_new = res.resolve(
                "artificial_analysis", "FutureModel Omega 9", "OpenAI", auto_promote=True, default_release_date="2026-12-01"
            )
            self.assertEqual(meta_new["release_date"], "2026-12-01")

    def test_format_display_name_and_family_inheritance(self) -> None:
        self.assertEqual(format_display_name("gpt-5.2-codex"), "GPT-5.2-Codex")
        self.assertEqual(format_display_name("glm-5.2"), "GLM-5.2")
        self.assertEqual(format_display_name("kimi-k2.7-code"), "Kimi K2.7 Code")
        self.assertEqual(format_display_name("grok-build-0.1"), "Grok Build 0.1")
        self.assertEqual(format_display_name("qwen3.6-27b"), "Qwen3.6-27B")
        self.assertEqual(format_display_name("grok-4.3"), "Grok 4.3")
        self.assertEqual(format_display_name("gpt-5.5"), "GPT-5.5")
        self.assertEqual(format_display_name("gpt-5.5-high"), "GPT-5.5 (High)")
        self.assertEqual(format_display_name("gpt-oss-120b (high)"), "gpt-oss-120b (high)")
        self.assertEqual(_infer_provider("North Mini Code", "Unknown"), "Cohere")
        self.assertEqual(_infer_provider("Qwen4 Max", "$3.27"), "Alibaba")

        # Qwen-3-8 canonical family key matches human-formatted Qwen3.8 siblings
        self.assertEqual(
            model_family_key("qwen-3-8-27b-xhigh", "Alibaba"),
            model_family_key("Qwen3.8 27B (medium)", "Alibaba"),
        )

        # Future effort variant inherits open-weights, license, release_date, and context_window from curated sibling
        with tempfile.TemporaryDirectory() as tmpdir:
            aliases_copy = Path(tmpdir) / "model_aliases.json"
            shutil.copy2(ALIASES_PATH, aliases_copy)
            res = EntityResolver(aliases_path=aliases_copy)

            _, tier_q, meta_q = res.resolve("artificial_analysis", "Qwen3.8 27B (minimal)", "Alibaba", auto_promote=True)
            self.assertEqual(tier_q, "tier2_auto_promoted")
            self.assertTrue(meta_q["is_open_weights"])
            self.assertEqual(meta_q["license"], "Apache-2.0")
            self.assertEqual(meta_q["release_date"], "2026-09-02")

            _, tier_d, meta_d = res.resolve("artificial_analysis", "DeepSeek V4.1 Flash 1017 (minimal)", "DeepSeek", auto_promote=True)
            self.assertEqual(tier_d, "tier2_auto_promoted")
            self.assertTrue(meta_d["is_open_weights"])
            self.assertEqual(meta_d["license"], "MIT")
            self.assertEqual(meta_d["release_date"], "2026-10-17")

    def test_stealth_model_never_auto_promoted(self) -> None:
        cid, tier, _ = self.resolver.resolve(
            "arena", "stealth-nebula-v1-preview-20261027", "Stealth Lab", auto_promote=True
        )
        self.assertEqual(tier, "tier3_quarantine")
        self.assertTrue(cid.startswith("unmatched-"))

    def test_pareto_frontier_calculation_and_single_source_guard(self) -> None:
        sample_models = [
            {"id": "cheap-good", "pricing": {"blended_per_1m_usd": 0.50}, "composite": {"unified_quality_score": 80.0}},
            {"id": "expensive-worse", "pricing": {"blended_per_1m_usd": 5.00}, "composite": {"unified_quality_score": 75.0}},
            {"id": "flagship-best", "pricing": {"blended_per_1m_usd": 15.00}, "composite": {"unified_quality_score": 96.0}},
        ]
        mark_pareto_frontier(sample_models)
        by_id = {m["id"]: m["composite"]["is_pareto_optimal"] for m in sample_models}
        self.assertTrue(by_id["cheap-good"])
        self.assertFalse(by_id["expensive-worse"])
        self.assertTrue(by_id["flagship-best"])

        guarded = [
            {"id": "single-src", "pricing": {"blended_per_1m_usd": 0.25}, "composite": {"sources_present": 1, "unified_quality_score": 99.0}},
            {"id": "dual-src", "pricing": {"blended_per_1m_usd": 0.50}, "composite": {"sources_present": 2, "unified_quality_score": 85.0}},
        ]
        mark_pareto_frontier(guarded)
        self.assertFalse(guarded[0]["composite"]["is_pareto_optimal"])
        self.assertTrue(guarded[1]["composite"]["is_pareto_optimal"])

    def test_end_to_end_bidirectional_coalescing_and_multi_row_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            raw_dir = tmp / "raw"
            pub_dir = tmp / "public_data"
            aliases_copy = tmp / "model_aliases.json"
            unmatched_copy = tmp / "unmatched_models.json"
            shutil.copy2(ALIASES_PATH, aliases_copy)

            for src in ("artificial_analysis", "epoch", "arena", "vals"):
                (raw_dir / src).mkdir(parents=True, exist_ok=True)
                (raw_dir / src / "latest.json").write_text(
                    json.dumps({"fetched_at": "2026-12-01T00:00:00Z", "release": "2026-12-01", "models": []}),
                    encoding="utf-8",
                )

            # Day 0: Vals releases "Gemini 5 Nova" BEFORE AA splits effort tiers; Epoch has multi-row gpt-5.5
            (raw_dir / "vals" / "latest.json").write_text(json.dumps({
                "fetched_at": "2026-12-01T00:00:00Z",
                "models": [
                    {
                        "vals_model_name": "Gemini 5 Nova",
                        "provider": "Unknown",
                        "vals_index": 70.0,
                        "finance_agent": 68.0,
                        "legal_bench": 72.0,
                        "tax_agent": 60.0,
                        "vibe_code": 65.0,
                        "cost_per_test_usd": 8.0,
                    }
                ],
            }), encoding="utf-8")
            (raw_dir / "epoch" / "latest.json").write_text(json.dumps({
                "fetched_at": "2026-12-01T00:00:00Z",
                "release": "2026-12-01",
                "models": [
                    {"epoch_model_name": "gpt-5.5", "display_name": "gpt-5.5", "provider": "OpenAI", "eci": 160.0, "eci_ci_low": 157.5, "eci_ci_high": 162.5, "coding_eci": 159.0, "math_eci": 161.0, "reasoning_eci": 160.5, "agentic_eci": 158.0, "knowledge_eci": 159.5, "benchmarks_evaluated": 14},
                    {"epoch_model_name": "gpt-5.5-high", "display_name": "gpt-5.5-high", "provider": "OpenAI", "eci": 162.0, "eci_ci_low": 159.5, "eci_ci_high": 164.5, "coding_eci": 161.0, "math_eci": 163.0, "reasoning_eci": 162.5, "agentic_eci": 160.0, "knowledge_eci": 161.5, "benchmarks_evaluated": 14},
                ],
            }), encoding="utf-8")

            day0 = build_unified_dataset(
                aliases_path=aliases_copy,
                raw_dir=raw_dir,
                public_data_dir=pub_dir,
                unmatched_path=unmatched_copy,
                min_sources=1,
            )
            day0_ids = {m["id"] for m in day0["models"]}
            self.assertIn("google-gemini-5-nova", day0_ids)

            # Day 1: AA arrives with "Gemini 5 Nova (xhigh)", "Gemini 5 Nova (high)", and "GPT-5.5 (xHigh)"
            (raw_dir / "artificial_analysis" / "latest.json").write_text(json.dumps({
                "fetched_at": "2026-12-02T00:00:00Z",
                "models": [
                    {"model_name": "Gemini 5 Nova (xhigh)", "provider": "Google", "context_window": 1000000, "open_weights": False, "intelligence_index": 62.0, "coding_index": 70.0, "math_index": 74.0, "output_tokens_per_second": 90.0, "ttft_seconds": 1.0, "input_price_per_1m": 1.0, "output_price_per_1m": 4.0, "blended_price_per_1m": 1.75},
                    {"model_name": "Gemini 5 Nova (high)", "provider": "Google", "context_window": 1000000, "open_weights": False, "intelligence_index": 58.0, "coding_index": 65.0, "math_index": 70.0, "output_tokens_per_second": 90.0, "ttft_seconds": 1.0, "input_price_per_1m": 0.5, "output_price_per_1m": 2.0, "blended_price_per_1m": 0.875},
                    {"model_name": "GPT-5.5 (xHigh)", "provider": "OpenAI", "context_window": 400000, "open_weights": False, "intelligence_index": 55.0, "coding_index": 60.0, "math_index": 65.0, "output_tokens_per_second": 80.0, "ttft_seconds": 1.2, "input_price_per_1m": 1.5, "output_price_per_1m": 6.0, "blended_price_per_1m": 2.625},
                ],
            }), encoding="utf-8")

            day1 = build_unified_dataset(
                aliases_path=aliases_copy,
                raw_dir=raw_dir,
                public_data_dir=pub_dir,
                unmatched_path=unmatched_copy,
                min_sources=1,
            )
            by_id = {m["id"]: m for m in day1["models"]}
            # Vals standard entry was retroactively coalesced into xhigh flagship and retired
            self.assertNotIn("google-gemini-5-nova", by_id)
            nova_xh = by_id["google-gemini-5-nova-xhigh"]
            self.assertEqual(nova_xh["composite"]["sources_present"], 2)
            self.assertIsNotNone(nova_xh["benchmarks"]["artificial_analysis"])
            self.assertIsNotNone(nova_xh["benchmarks"]["vals"])
            self.assertIn("google-gemini-5-nova-high", by_id)
            # Multi-row Epoch family ("gpt-5.5" + "gpt-5.5-high") did NOT wrongly collapse into AA's "GPT-5.5 (xHigh)"
            self.assertIn("openai-gpt-5-5", by_id)
            self.assertIn("openai-gpt-5-5-high", by_id)
            self.assertIn("openai-gpt-5-5-xhigh", by_id)

    def test_epoch_snapshot_release_ignored_and_auto_metadata_upgraded(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            raw_dir = tmp / "raw"
            pub_dir = tmp / "public_data"
            aliases_copy = tmp / "model_aliases.json"
            unmatched_copy = tmp / "unmatched_models.json"
            shutil.copy2(ALIASES_PATH, aliases_copy)

            for src in ("artificial_analysis", "epoch", "arena", "vals"):
                (raw_dir / src).mkdir(parents=True, exist_ok=True)
                (raw_dir / src / "latest.json").write_text(
                    json.dumps({"fetched_at": "2026-12-05T00:00:00Z", "release": "2026-12-05", "models": []}),
                    encoding="utf-8",
                )

            # Epoch snapshot release ("2026-12-05") must NOT override item's first_seen ("2026-12-03")
            ep_path = raw_dir / "epoch" / "latest.json"
            ep_path.write_text(json.dumps({
                "fetched_at": "2026-12-05T00:00:00Z",
                "release": "2026-12-05",
                "models": [
                    {
                        "epoch_model_name": "grok-build-9.9",
                        "display_name": "grok-build-9.9",
                        "provider": "Unknown",
                        "first_seen": "2026-12-03",
                        "eci": 165.0,
                        "eci_ci_low": 162.5,
                        "eci_ci_high": 167.5,
                        "coding_eci": 166.0,
                        "math_eci": 164.0,
                        "reasoning_eci": 165.0,
                        "agentic_eci": 165.5,
                        "knowledge_eci": 164.5,
                        "benchmarks_evaluated": 12,
                    }
                ],
            }), encoding="utf-8")

            build1 = build_unified_dataset(
                aliases_path=aliases_copy,
                raw_dir=raw_dir,
                public_data_dir=pub_dir,
                unmatched_path=unmatched_copy,
                min_sources=1,
            )
            by_id1 = {m["id"]: m for m in build1["models"]}
            g = by_id1["xai-grok-build-9-9"]
            self.assertEqual(g["display_name"], "Grok Build 9.9")
            self.assertEqual(g["release_date"], "2026-12-03")

            # Later, enricher fills in true upstream release_date, context_window, and open_weights
            ep_data = json.loads(ep_path.read_text(encoding="utf-8"))
            ep_data["models"][0]["release_date"] = "2026-08-19"
            ep_data["models"][0]["context_window"] = 256000
            ep_data["models"][0]["open_weights"] = True
            ep_data["models"][0]["license"] = "Apache-2.0"
            ep_path.write_text(json.dumps(ep_data), encoding="utf-8")

            build2 = build_unified_dataset(
                aliases_path=aliases_copy,
                raw_dir=raw_dir,
                public_data_dir=pub_dir,
                unmatched_path=unmatched_copy,
                min_sources=1,
            )
            by_id2 = {m["id"]: m for m in build2["models"]}
            g2 = by_id2["xai-grok-build-9-9"]
            self.assertEqual(g2["release_date"], "2026-08-19")
            self.assertEqual(g2["context_window"], 256000)
            self.assertTrue(g2["is_open_weights"])
            self.assertEqual(g2["license"], "Apache-2.0")

    def test_curated_single_source_protected_from_arena_variant_coalescing_and_historical_quarantine(self) -> None:
        self.assertEqual(_infer_provider("Grok 4.7 (xhigh)", "SpaceXAI"), "xAI")
        self.assertEqual(_infer_provider("GLM-5.3 (max)", "Z AI"), "Z.AI")
        self.assertEqual(_infer_provider("Kimi K3.1 Pro", "Kimi"), "Moonshot AI")
        self.assertEqual(_infer_provider("K2 Horizon 375B A23B", "Institute of Foundation Models"), "IFM")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            raw_dir = tmp / "raw"
            pub_dir = tmp / "public_data"
            aliases_copy = tmp / "model_aliases.json"
            unmatched_copy = tmp / "unmatched_models.json"
            shutil.copy2(ALIASES_PATH, aliases_copy)

            for src in ("artificial_analysis", "epoch", "arena", "vals"):
                (raw_dir / src).mkdir(parents=True, exist_ok=True)
                (raw_dir / src / "latest.json").write_text(
                    json.dumps({"fetched_at": "2026-11-13T00:00:00Z", "release": "2026-06-25", "models": []}),
                    encoding="utf-8",
                )

            (raw_dir / "epoch" / "latest.json").write_text(json.dumps({
                "fetched_at": "2026-11-13T00:00:00Z",
                "release": "2026-06-25",
                "models": [
                    {
                        "epoch_model_name": "glm-5.2",
                        "display_name": "GLM-5.2",
                        "provider": "Z.AI",
                        "eci": 153.1,
                        "eci_ci_low": 151.0,
                        "eci_ci_high": 155.2,
                        "coding_eci": 154.0,
                        "math_eci": 152.5,
                        "reasoning_eci": 153.0,
                        "agentic_eci": 152.0,
                        "knowledge_eci": 153.2,
                        "benchmarks_evaluated": 10,
                    }
                ],
            }), encoding="utf-8")

            # Arena introduces both an untagged glm-5.2-high effort variant and a pre-2026 legacy Arena-only model
            (raw_dir / "arena" / "latest.json").write_text(json.dumps({
                "fetched_at": "2026-11-13T00:00:00Z",
                "models": [
                    {
                        "arena_model_id": "glm-5.2-high",
                        "display_name": "glm-5.2-high",
                        "organization": "Z AI",
                        "license": "MIT",
                        "text_elo": 1410,
                        "text_ci_lower": 1404,
                        "text_ci_upper": 1416,
                        "coding_elo": 1420,
                        "vision_elo": None,
                        "votes": 5000,
                    },
                    {
                        "arena_model_id": "legacy-chat-20240501",
                        "display_name": "Legacy Chat 2024",
                        "organization": "Cohere",
                        "license": "Proprietary",
                        "text_elo": 1240,
                        "text_ci_lower": 1234,
                        "text_ci_upper": 1246,
                        "coding_elo": 1240,
                        "vision_elo": None,
                        "votes": 4000,
                    },
                ],
            }), encoding="utf-8")

            built = build_unified_dataset(
                aliases_path=aliases_copy,
                raw_dir=raw_dir,
                public_data_dir=pub_dir,
                unmatched_path=unmatched_copy,
                min_sources=1,
            )
            by_id = {m["id"]: m for m in built["models"]}
            self.assertIn("zai-glm-5-2", by_id)
            self.assertIsNotNone(by_id["zai-glm-5-2"]["benchmarks"]["epoch"])
            self.assertNotIn("cohere-legacy-chat", by_id)

            saved_registry = json.loads(aliases_copy.read_text(encoding="utf-8"))
            saved_cids = {m["canonical_id"] for m in saved_registry["models"]}
            self.assertIn("zai-glm-5-2", saved_cids)
            self.assertNotIn("cohere-legacy-chat", saved_cids)

    def test_provider_case_mmdd_and_verified_item_date_overrides_sibling(self) -> None:
        self.assertEqual(_infer_provider("ERNIE 5.1", "baidu"), "Baidu")
        self.assertEqual(_infer_provider("ERNIE 5.1", "Unknown"), "Baidu")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            raw_dir = tmp / "raw"
            pub_dir = tmp / "public_data"
            aliases_copy = tmp / "model_aliases.json"
            unmatched_copy = tmp / "unmatched_models.json"
            shutil.copy2(ALIASES_PATH, aliases_copy)
            raw_aliases = json.loads(aliases_copy.read_text(encoding="utf-8"))
            raw_aliases["models"] = [m for m in raw_aliases["models"] if not m.get("auto_promoted")]
            aliases_copy.write_text(json.dumps(raw_aliases, indent=2) + "\n", encoding="utf-8")

            for src in ("artificial_analysis", "epoch", "arena", "vals"):
                (raw_dir / src).mkdir(parents=True, exist_ok=True)
                (raw_dir / src / "latest.json").write_text(
                    json.dumps({"fetched_at": "2026-11-13T00:00:00Z", "release": "2026-11-13", "models": []}),
                    encoding="utf-8",
                )

            (raw_dir / "arena" / "latest.json").write_text(json.dumps({
                "fetched_at": "2026-11-13T00:00:00Z",
                "models": [
                    {
                        "arena_model_id": "Claude Opus 4.6",
                        "display_name": "Claude Opus 4.6",
                        "organization": "anthropic",
                        "license": "Proprietary",
                        "release_date": "2026-02-17",
                        "metadata_verified": True,
                        "text_elo": 1496,
                        "text_ci_lower": 1490,
                        "text_ci_upper": 1502,
                        "coding_elo": 1496,
                        "vision_elo": None,
                        "votes": 5000,
                    },
                    {
                        "arena_model_id": "Grok 4.20 Beta (Reasoning, 0309)",
                        "display_name": "Grok 4.20 Beta (Reasoning, 0309)",
                        "organization": "xai",
                        "license": "Proprietary",
                        "text_elo": 1472,
                        "text_ci_lower": 1466,
                        "text_ci_upper": 1478,
                        "coding_elo": 1472,
                        "vision_elo": None,
                        "votes": 5000,
                    },
                    {
                        "arena_model_id": "ERNIE 5.1",
                        "display_name": "ERNIE 5.1",
                        "organization": "baidu",
                        "license": "Proprietary",
                        "text_elo": 1467,
                        "text_ci_lower": 1461,
                        "text_ci_upper": 1473,
                        "coding_elo": 1467,
                        "vision_elo": None,
                        "votes": 5000,
                    },
                ],
            }), encoding="utf-8")

            built = build_unified_dataset(
                aliases_path=aliases_copy,
                raw_dir=raw_dir,
                public_data_dir=pub_dir,
                unmatched_path=unmatched_copy,
                min_sources=1,
            )
            by_id = {m["id"]: m for m in built["models"]}
            # Sibling date must not block item's direct verified 2026-02-17 release date
            self.assertIn("anthropic-claude-opus-4-6", by_id)
            self.assertEqual(by_id["anthropic-claude-opus-4-6"]["release_date"], "2026-02-17")
            self.assertEqual(by_id["xai-grok-4-20-beta-reasoning"]["release_date"], "2026-03-09")
            self.assertEqual(by_id["baidu-ernie-5-1"]["provider"], "Baidu")

    def test_mmdd_year_wraparound_and_order_independent_step5b_backfill(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            raw_dir = tmp / "raw"
            pub_dir = tmp / "public_data"
            aliases_copy = tmp / "model_aliases.json"
            unmatched_copy = tmp / "unmatched_models.json"
            shutil.copy2(ALIASES_PATH, aliases_copy)
            raw_aliases = json.loads(aliases_copy.read_text(encoding="utf-8"))
            raw_aliases["models"] = [m for m in raw_aliases["models"] if not m.get("auto_promoted")]
            aliases_copy.write_text(json.dumps(raw_aliases, indent=2) + "\n", encoding="utf-8")

            for src in ("artificial_analysis", "epoch", "arena", "vals"):
                (raw_dir / src).mkdir(parents=True, exist_ok=True)
                (raw_dir / src / "latest.json").write_text(
                    json.dumps({"fetched_at": "2026-11-13T00:00:00Z", "release": "2026-11-13", "models": []}),
                    encoding="utf-8",
                )

            # Higher-Elo undated sibling appears FIRST before later (0309) stamped sibling,
            # plus (1203) December checkpoint that wraps around to 2025-12-03 and gets quarantined.
            (raw_dir / "arena" / "latest.json").write_text(json.dumps({
                "fetched_at": "2026-11-13T00:00:00Z",
                "models": [
                    {
                        "arena_model_id": "Grok 4.20 Beta 1",
                        "display_name": "Grok 4.20 Beta 1",
                        "organization": "xai",
                        "license": "Proprietary",
                        "text_elo": 1475,
                        "text_ci_lower": 1469,
                        "text_ci_upper": 1481,
                        "coding_elo": 1475,
                        "vision_elo": None,
                        "votes": 5000,
                    },
                    {
                        "arena_model_id": "Grok 4.20 Beta (Reasoning, 0309)",
                        "display_name": "Grok 4.20 Beta (Reasoning, 0309)",
                        "organization": "xai",
                        "license": "Proprietary",
                        "text_elo": 1472,
                        "text_ci_lower": 1466,
                        "text_ci_upper": 1478,
                        "coding_elo": 1472,
                        "vision_elo": None,
                        "votes": 5000,
                    },
                    {
                        "arena_model_id": "ERNIE-5.0-Preview (1203)",
                        "display_name": "ERNIE-5.0-Preview (1203)",
                        "organization": "baidu",
                        "license": "Proprietary",
                        "text_elo": 1449,
                        "text_ci_lower": 1443,
                        "text_ci_upper": 1455,
                        "coding_elo": 1449,
                        "vision_elo": None,
                        "votes": 5000,
                    },
                ],
            }), encoding="utf-8")

            built = build_unified_dataset(
                aliases_path=aliases_copy,
                raw_dir=raw_dir,
                public_data_dir=pub_dir,
                unmatched_path=unmatched_copy,
                min_sources=1,
            )
            by_id = {m["id"]: m for m in built["models"]}
            self.assertEqual(by_id["xai-grok-4-20-beta-1"]["release_date"], "2026-03-09")
            self.assertEqual(by_id["xai-grok-4-20-beta-reasoning"]["release_date"], "2026-03-09")
            # (1203) in Nov 2026 resolves to 2025-12-03 (< 2026-01-01) and gets quarantined
            self.assertNotIn("baidu-ernie-5-0", by_id)
            saved_cids = {m["canonical_id"] for m in json.loads(aliases_copy.read_text(encoding="utf-8"))["models"]}
            self.assertNotIn("baidu-ernie-5-0", saved_cids)

    def test_min_sources_gate_auto_graduation_and_capability_calibration(self) -> None:
        # 1. Downward-only Bayesian shrinkage prevents inflated 2/4 scores without lifting weak 2/4 models
        high_partial = compute_weighted_composite(
            {"aa": 92.0, "ep": None, "ar": None, "va": 92.0},
            {"aa": 0.30, "ep": 0.30, "ar": 0.15, "va": 0.25},
        )
        self.assertGreater(high_partial, 75.0)
        self.assertLess(high_partial, 92.0)

        low_partial = compute_weighted_composite(
            {"aa": 6.0, "ep": None, "ar": 4.0, "va": None},
            {"aa": 0.30, "ep": 0.30, "ar": 0.15, "va": 0.25},
        )
        self.assertLessEqual(low_partial, 6.0)

        # 2. Sparse capability coverage guard rejects < 35% weighted domain coverage
        sparse_cap = compute_capability_score(
            {"va_vals_index": None, "va_finance": None, "va_legal": None, "va_tax": None, "ep_know": 88.0},
            {"va_vals_index": 0.35, "va_finance": 0.22, "va_legal": 0.22, "va_tax": 0.11, "ep_know": 0.10},
        )
        self.assertIsNone(sparse_cap)
        full_cap = compute_capability_score(
            {"aa_code": 90.0, "ep_code": 84.0, "ar_code": 80.0, "va_vibe": 86.0},
            {"aa_code": 0.40, "ep_code": 0.25, "ar_code": 0.20, "va_vibe": 0.15},
        )
        self.assertIsNotNone(full_cap)
        self.assertGreaterEqual(full_cap, 80.0)

        # 3. Default min_sources=2 gates 1/4 releases while preserving registry telemetry, then graduates on Day 1
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            raw_dir = tmp / "raw"
            pub_dir = tmp / "public_data"
            aliases_copy = tmp / "model_aliases.json"
            unmatched_copy = tmp / "unmatched_models.json"
            shutil.copy2(ALIASES_PATH, aliases_copy)

            for src in ("artificial_analysis", "epoch", "arena", "vals"):
                (raw_dir / src).mkdir(parents=True, exist_ok=True)
                (raw_dir / src / "latest.json").write_text(
                    json.dumps({"fetched_at": "2026-12-01T00:00:00Z", "release": "2026-12-01", "models": []}),
                    encoding="utf-8",
                )

            # Day 0: Anchor model has 2/4 (AA + Vals), while new release "Gemini 5 Nebula (High)" has only 1/4 (AA)
            (raw_dir / "artificial_analysis" / "latest.json").write_text(json.dumps({
                "fetched_at": "2026-12-01T00:00:00Z",
                "models": [
                    {"model_name": "Gemini 4 Carbon (High)", "provider": "Google", "context_window": 1000000, "open_weights": False, "intelligence_index": 60.0, "coding_index": 68.0, "math_index": 72.0, "output_tokens_per_second": 95.0, "ttft_seconds": 1.0, "input_price_per_1m": 1.5, "output_price_per_1m": 6.0, "blended_price_per_1m": 2.625},
                    {"model_name": "Gemini 5 Nebula (High)", "provider": "Google", "release_date": "2026-11-30", "context_window": 1000000, "open_weights": False, "intelligence_index": 63.0, "coding_index": 71.0, "math_index": 75.0, "output_tokens_per_second": 90.0, "ttft_seconds": 1.0, "input_price_per_1m": 1.25, "output_price_per_1m": 5.0, "blended_price_per_1m": 2.188},
                ],
            }), encoding="utf-8")
            (raw_dir / "vals" / "latest.json").write_text(json.dumps({
                "fetched_at": "2026-12-01T00:00:00Z",
                "models": [
                    {"vals_model_name": "Gemini 4 Carbon (High)", "provider": "Google", "vals_index": 70.0, "finance_agent": 68.0, "legal_bench": 72.0, "tax_agent": 62.0, "vibe_code": 64.0, "cost_per_test_usd": 6.0},
                ],
            }), encoding="utf-8")

            day0 = build_unified_dataset(
                aliases_path=aliases_copy,
                raw_dir=raw_dir,
                public_data_dir=pub_dir,
                unmatched_path=unmatched_copy,
            )
            day0_ids = {m["id"] for m in day0["models"]}
            self.assertIn("google-gemini-4-carbon-high", day0_ids)
            self.assertNotIn("google-gemini-5-nebula-high", day0_ids)

            saved_day0 = json.loads(aliases_copy.read_text(encoding="utf-8"))
            saved_day0_map = {m["canonical_id"]: m for m in saved_day0["models"]}
            self.assertIn("google-gemini-5-nebula-high", saved_day0_map)
            self.assertEqual(saved_day0_map["google-gemini-5-nebula-high"]["release_date"], "2026-11-30")
            unmatched_day0 = json.loads(unmatched_copy.read_text(encoding="utf-8"))
            self.assertEqual(unmatched_day0["unmatched_count"], 0)

            # Day 1: Arena arrives with Gemini 5 Nebula -> graduates automatically into unified fleet with >=2 sources & capabilities
            (raw_dir / "arena" / "latest.json").write_text(json.dumps({
                "fetched_at": "2026-12-02T00:00:00Z",
                "models": [
                    {"arena_model_id": "gemini-5-nebula-high", "display_name": "Gemini 5 Nebula (High)", "organization": "Google", "license": "Proprietary", "text_elo": 1495, "text_ci_lower": 1488, "text_ci_upper": 1502, "coding_elo": 1505, "vision_elo": None, "votes": 5200},
                ],
            }), encoding="utf-8")

            day1 = build_unified_dataset(
                aliases_path=aliases_copy,
                raw_dir=raw_dir,
                public_data_dir=pub_dir,
                unmatched_path=unmatched_copy,
            )
            day1_by_id = {m["id"]: m for m in day1["models"]}
            self.assertIn("google-gemini-5-nebula-high", day1_by_id)
            nebula = day1_by_id["google-gemini-5-nebula-high"]
            self.assertEqual(nebula["composite"]["sources_present"], 2)
            self.assertEqual(nebula["release_date"], "2026-11-30")
            self.assertIsNotNone(nebula["capabilities"]["coding"])
            self.assertIsNotNone(nebula["capabilities"]["reasoning"])
            self.assertIsNotNone(nebula["capabilities"]["chat"])

    def test_provider_hints_and_derivative_based_on_clauses(self) -> None:
        expected_hints = [
            ("A.X-K2", "Unknown", "SK Telecom"),
            ("JoyAI-VL-Preview", "Unknown", "Joy Future Academy"),
            ("JoyAI-VL-Preview", "Joy AI", "Joy Future Academy"),
            ("Beam 1.0", "Unknown", "Reflection AI"),
            ("Ling 3.1 Flash 1019", "Unknown", "InclusionAI"),
            ("Ring-flash-2.0", "Unknown", "InclusionAI"),
            ("Inkling 2 Small", "Unknown", "Thinking Machines"),
            ("Hermes 4 - Llama-3.1 70B Non-reasoning", "Unknown", "Nous Research"),
            ("HyperNova 60B 2605 High, Based on gpt-oss-120b", "Unknown", "Multiverse Computing"),
            ("INTELLECT-3 Based on GLM-4.5-Air", "Unknown", "Prime Intellect"),
            ("Nex-N2-Pro Based on Qwen3.5-397B-A17B", "Unknown", "Nex AGI"),
            ("Molmo 2 8B", "Allen Institute for AI", "AllenAI"),
            ("Ministral 14B 2512", "Unknown", "Mistral AI"),
            ("Tri-21B", "Unknown", "Trillion Labs"),
            ("Motif-2-12.7B", "Unknown", "Motif Technologies"),
            ("o3 (high)", "Unknown", "OpenAI"),
        ]
        for model_name, raw_prov, exp_prov in expected_hints:
            self.assertEqual(_infer_provider(model_name, raw_prov), exp_prov, msg=f"{model_name!r} / {raw_prov!r}")

        with tempfile.TemporaryDirectory() as tmpdir:
            aliases_copy = Path(tmpdir) / "model_aliases.json"
            shutil.copy2(ALIASES_PATH, aliases_copy)
            res = EntityResolver(aliases_path=aliases_copy)

            cid_ax, tier_ax, meta_ax = res.resolve("artificial_analysis", "A.X-K2", "Unknown", auto_promote=True)
            self.assertEqual(cid_ax, "sk-telecom-a-x-k2")
            self.assertNotEqual(tier_ax, "tier3_quarantine")
            self.assertEqual(meta_ax["provider"], "SK Telecom")

            cid_ax3, tier_ax3, meta_ax3 = res.resolve("artificial_analysis", "A.X-K3", "Unknown", auto_promote=True)
            self.assertEqual(cid_ax3, "sk-telecom-a-x-k3")
            self.assertEqual(tier_ax3, "tier2_auto_promoted")
            self.assertEqual(meta_ax3["provider"], "SK Telecom")

            cid_joy, tier_joy, meta_joy = res.resolve("artificial_analysis", "JoyAI-VL-Preview", "Unknown", auto_promote=True)
            self.assertEqual(cid_joy, "joy-future-academy-joyai-vl")
            self.assertNotEqual(tier_joy, "tier3_quarantine")
            self.assertEqual(meta_joy["provider"], "Joy Future Academy")

            cid_joy2, tier_joy2, meta_joy2 = res.resolve("artificial_analysis", "JoyAI-VL-2-Preview", "Unknown", auto_promote=True)
            self.assertEqual(cid_joy2, "joy-future-academy-joyai-vl-2")
            self.assertEqual(tier_joy2, "tier2_auto_promoted")
            self.assertEqual(meta_joy2["provider"], "Joy Future Academy")
            self.assertEqual(len(res.unmatched_queue), 0)

    def test_amazon_ergo_and_v1_provider_prefix_cross_source_resolution(self) -> None:
        self.assertEqual(_infer_provider("Ergo 1.0", "Unknown"), "Amazon")
        self.assertEqual(_infer_provider("ergo-1.0", "Unknown"), "Amazon")
        self.assertEqual(_infer_provider("Amazon Ergo", "Unknown"), "Amazon")
        # Word-boundary guard prevents false positives on unrelated words containing "ergo"
        self.assertEqual(_infer_provider("Ergonomic-7B", "Unknown"), "Unknown")

        # Curated amazon-ergo matches AA, Epoch, and Vals (even with Unknown provider)
        cid_aa, _, _ = self.resolver.resolve("artificial_analysis", "Amazon Ergo", "Amazon", auto_promote=False)
        cid_ep, _, _ = self.resolver.resolve("epoch", "ergo-1.0", "Amazon", auto_promote=False)
        cid_va, _, _ = self.resolver.resolve("vals", "Ergo 1.0", "Unknown", auto_promote=False)
        self.assertEqual(cid_aa, "amazon-ergo")
        self.assertEqual(cid_ep, "amazon-ergo")
        self.assertEqual(cid_va, "amazon-ergo")

        # General v1.0 + provider-prefix equivalence works for uncurated future releases too
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            raw_dir = tmp / "raw"
            pub_dir = tmp / "public_data"
            aliases_copy = tmp / "model_aliases.json"
            unmatched_copy = tmp / "unmatched_models.json"
            shutil.copy2(ALIASES_PATH, aliases_copy)

            res = EntityResolver(aliases_path=aliases_copy)
            c1, t1, _ = res.resolve("artificial_analysis", "Amazon Stratus", "Amazon", auto_promote=True)
            c2, t2, _ = res.resolve("epoch", "stratus-1.0", "Amazon", auto_promote=True)
            c3, t3, _ = res.resolve("vals", "Stratus 2.0", "Amazon", auto_promote=True)
            self.assertEqual(c1, "amazon-stratus")
            self.assertEqual(t1, "tier2_auto_promoted")
            self.assertEqual(c2, "amazon-stratus")
            self.assertEqual(t2, "tier2_normalized")
            self.assertEqual(c3, "amazon-stratus-2-0")
            self.assertEqual(t3, "tier2_auto_promoted")

            # End-to-end build_unified_dataset graduates Amazon Ergo across AA + Epoch + Vals (Unknown provider)
            for src in ("artificial_analysis", "epoch", "arena", "vals"):
                (raw_dir / src).mkdir(parents=True, exist_ok=True)
                (raw_dir / src / "latest.json").write_text(
                    json.dumps({"fetched_at": "2026-12-03T00:00:00Z", "release": "2026-11-06", "models": []}),
                    encoding="utf-8",
                )
            (raw_dir / "artificial_analysis" / "latest.json").write_text(json.dumps({
                "fetched_at": "2026-12-03T00:00:00Z",
                "models": [
                    {"model_name": "Amazon Ergo", "provider": "Amazon", "context_window": 1000000, "open_weights": True, "intelligence_index": 38.0, "coding_index": 42.0, "math_index": 45.0, "output_tokens_per_second": 400.0, "ttft_seconds": 0.5, "input_price_per_1m": 1.0, "output_price_per_1m": 3.0, "blended_price_per_1m": 1.5},
                ],
            }), encoding="utf-8")
            (raw_dir / "epoch" / "latest.json").write_text(json.dumps({
                "fetched_at": "2026-12-03T00:00:00Z",
                "release": "2026-11-06",
                "models": [
                    {"epoch_model_name": "ergo-1.0", "display_name": "Ergo 1.0", "provider": "Amazon", "eci": 155.0, "eci_ci_low": 152.0, "eci_ci_high": 158.0, "coding_eci": 156.0, "math_eci": 154.0, "reasoning_eci": 155.0, "agentic_eci": 153.0, "knowledge_eci": 154.5, "benchmarks_evaluated": 8},
                ],
            }), encoding="utf-8")
            (raw_dir / "vals" / "latest.json").write_text(json.dumps({
                "fetched_at": "2026-12-03T00:00:00Z",
                "models": [
                    {"vals_model_name": "Ergo 1.0", "provider": "Unknown", "vals_index": 56.24, "finance_agent": 54.0, "legal_bench": 44.0, "tax_agent": 32.0, "vibe_code": 71.0, "cost_per_test_usd": 2.18},
                ],
            }), encoding="utf-8")

            built = build_unified_dataset(
                aliases_path=aliases_copy,
                raw_dir=raw_dir,
                public_data_dir=pub_dir,
                unmatched_path=unmatched_copy,
            )
            by_id = {m["id"]: m for m in built["models"]}
            self.assertIn("amazon-ergo", by_id)
            ergo = by_id["amazon-ergo"]
            self.assertEqual(ergo["provider"], "Amazon")
            self.assertEqual(ergo["composite"]["sources_present"], 3)
            self.assertIsNotNone(ergo["benchmarks"]["artificial_analysis"])
            self.assertIsNotNone(ergo["benchmarks"]["epoch"])
            self.assertIsNotNone(ergo["benchmarks"]["vals"])

    def test_preview_canonical_never_swallows_ga_release(self) -> None:
        # Step 5 GA resolves separately from Step 5 Preview, while preview variants stay on Step 5 Preview
        cid_ga, _, _ = self.resolver.resolve("artificial_analysis", "Step 5", "StepFun", auto_promote=False)
        cid_prev_1, _, _ = self.resolver.resolve("artificial_analysis", "Step 5 Preview", "StepFun", auto_promote=False)
        cid_prev_2, _, _ = self.resolver.resolve("epoch", "Step 5 (Preview)", "StepFun", auto_promote=False)
        self.assertEqual(cid_ga, "stepfun-step-5")
        self.assertEqual(cid_prev_1, "stepfun-step-5-preview")
        self.assertEqual(cid_prev_2, "stepfun-step-5-preview")
        self.assertNotEqual(
            model_family_key("stepfun-step-5", "StepFun"),
            model_family_key("stepfun-step-5-preview", "StepFun"),
        )
        self.assertNotEqual(
            model_family_key("tencent-hy4", "Tencent"),
            model_family_key("tencent-hy4-preview", "Tencent"),
        )

        # Even if a GA model is NOT pre-registered in model_aliases.json, it must not match a *-preview canonical ID
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            aliases_copy = tmp / "model_aliases.json"
            raw_aliases = json.loads(ALIASES_PATH.read_text(encoding="utf-8"))
            raw_aliases["models"] = [m for m in raw_aliases["models"] if m["canonical_id"] != "stepfun-step-5"]
            aliases_copy.write_text(json.dumps(raw_aliases, indent=2) + "\n", encoding="utf-8")

            res = EntityResolver(aliases_path=aliases_copy)
            cid_unreg_ga, tier_ga, _ = res.resolve("artificial_analysis", "Step 5", "StepFun", auto_promote=False)
            self.assertEqual(tier_ga, "tier3_quarantine")
            self.assertEqual(cid_unreg_ga, "unmatched-step-5")

            cid_auto_ga, tier_auto, _ = res.resolve("artificial_analysis", "Step 5", "StepFun", auto_promote=True)
            self.assertEqual(cid_auto_ga, "stepfun-step-5")
            self.assertEqual(tier_auto, "tier2_auto_promoted")

            cid_prev_still, _, _ = res.resolve("epoch", "Step 5 (Preview)", "StepFun", auto_promote=True)
            self.assertEqual(cid_prev_still, "stepfun-step-5-preview")

            # Epoch preview alias for a non-preview canonical (Gemini 3.1 Pro High) still resolves cleanly
            cid_gem, _, _ = res.resolve("epoch", "gemini-3.1-pro-preview-high", "Google", auto_promote=False)
            self.assertEqual(cid_gem, "google-gemini-3-1-pro-high")

    def test_mmdd_checkpoint_versions_never_collide(self) -> None:
        self.assertEqual(normalize_slug("DeepSeek V4.1 Flash 1214"), "deepseek-v4-1-flash-1214")
        self.assertEqual(normalize_slug("DeepSeek V4.1 Flash 1017"), "deepseek-v4-1-flash-1017")
        self.assertNotEqual(
            normalize_slug("DeepSeek V4.1 Flash 1214"),
            normalize_slug("DeepSeek V4.1 Flash 1017"),
        )

        # Parenthesized Arena MMDD tags and full YYYYMMDD suffixes still normalize cleanly
        self.assertEqual(normalize_slug("Grok 4.20 Beta (Reasoning, 0309)"), "grok-4-20-beta-reasoning")
        self.assertEqual(normalize_slug("Grok 4.20 Multi-Agent Beta (0309)"), "grok-4-20-multi-agent-beta")
        self.assertEqual(normalize_slug("ERNIE-5.0-Preview (1203)"), "ernie-5-0")
        self.assertEqual(normalize_slug("openai/GPT-5.6-Sol (Thinking)-20261015"), "gpt-5-6-sol")

        # 1214 and 1017 resolve to their distinct canonicals across Vals and Epoch
        for src, name_1214, name_1017 in (
            ("vals", "DeepSeek V4.1 Flash 1214", "DeepSeek V4.1 Flash 1017"),
            ("epoch", "deepseek-v4.1-flash-1214", "deepseek-v4.1-flash-1017"),
        ):
            cid_1214, _, _ = self.resolver.resolve(src, name_1214, "DeepSeek", auto_promote=False)
            cid_1017, _, _ = self.resolver.resolve(src, name_1017, "DeepSeek", auto_promote=False)
            self.assertEqual(cid_1214, "deepseek-v4-1-flash-1214-max")
            self.assertEqual(cid_1017, "deepseek-v4-1-flash-1017")

        # Hypothetical future uncurated checkpoints (bare or parenthesized) never collide with 1017 or 1214
        for future_name in ("DeepSeek V4.1 Flash 1230", "DeepSeek V4.1 Flash (1230)"):
            cid_future, tier_future, _ = self.resolver.resolve(
                "vals", future_name, "DeepSeek", auto_promote=False
            )
            self.assertEqual(tier_future, "tier3_quarantine")
            self.assertNotIn(cid_future, ("deepseek-v4-1-flash-1017", "deepseek-v4-1-flash-1214-max"))

    def test_epoch_organization_aliases_and_comma_splitting(self) -> None:
        self.assertEqual(_infer_provider("Gemini 4 Neon", "Google DeepMind"), "Google")
        self.assertEqual(_infer_provider("Muse Wonder", "Meta AI"), "Meta")
        self.assertEqual(_infer_provider("GLM-5.4", "Z.ai (Zhipu AI)"), "Z.AI")
        self.assertEqual(_infer_provider("Mistral 5 Flash Preview", "Mistral AI,Nvidia"), "Mistral AI")
        self.assertEqual(_infer_provider("Falcon 3", "Technology Innovation Institute"), "TII")
        self.assertEqual(_infer_provider("Phi-4", "Microsoft Research"), "Microsoft")

    def test_codename_tokens_block_fuzzy_collisions(self) -> None:
        cid, tier, _ = self.resolver.resolve("epoch", "Gemini 4 Argon (Medium)", "Google", auto_promote=False)
        self.assertNotEqual(cid, "google-gemini-4-carbon-medium")
        self.assertEqual(tier, "tier3_quarantine")


if __name__ == "__main__":
    unittest.main()
