"""Unit tests for Phase 1 Ingestion Adapters and Last-Known-Good (LKG) fallback."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import urllib.error

from scripts.ingest.base_fetcher import BaseFetcher
from scripts.ingest.fetch_artificial_analysis import ArtificialAnalysisFetcher
from scripts.ingest.fetch_arena import ArenaFetcher
from scripts.ingest.fetch_epoch import EpochFetcher
from scripts.ingest.fetch_vals import ValsFetcher
from scripts.ingest.metadata_enricher import (
    enrich_snapshots,
    is_compatible_variant_match,
    match_openrouter_model,
    parse_aa_model_page,
    reconcile_enriched_metadata,
)
from scripts.transform.entity_resolver import ALIASES_PATH


class TestIngestionAdapters(unittest.TestCase):
    def test_offline_lkg_fallback_for_all_sources(self) -> None:
        adapters = [
            ArtificialAnalysisFetcher(offline_mode=True),
            EpochFetcher(offline_mode=True),
            ArenaFetcher(offline_mode=True),
            ValsFetcher(offline_mode=True),
        ]
        for adapter in adapters:
            snap = adapter.run()
            self.assertEqual(snap["fetch_status"], "cached_fallback")
            self.assertGreaterEqual(len(snap["models"]), 30)
            self.assertIn("source_url", snap)
            self.assertIn("fetched_at", snap)

    def test_epoch_fit_1d_irt_monotonicity_and_bounds(self) -> None:
        # Higher observed score on identical benchmarks must yield strictly higher IRT ECI estimate
        obs_low = [(0.35, 155.0, 0.15), (0.25, 165.0, 0.18)]
        obs_mid = [(0.60, 155.0, 0.15), (0.45, 165.0, 0.18)]
        obs_high = [(0.90, 155.0, 0.15), (0.80, 165.0, 0.18)]
        e_low = EpochFetcher.fit_1d_irt(obs_low, prior_eci=155.0, sigma_prior=20.0)
        e_mid = EpochFetcher.fit_1d_irt(obs_mid, prior_eci=155.0, sigma_prior=20.0)
        e_high = EpochFetcher.fit_1d_irt(obs_high, prior_eci=155.0, sigma_prior=20.0)
        self.assertLess(e_low, e_mid)
        self.assertLess(e_mid, e_high)
        self.assertGreaterEqual(e_low, 20.0)
        self.assertLessEqual(e_high, 250.0)

    def test_incremental_merge_preserves_existing_models(self) -> None:
        adapter = ValsFetcher(offline_mode=True)
        merged = adapter.merge_with_lkg([
            {
                "vals_model_name": "Claude Fable 5.2 (Max)",
                "provider": "Anthropic",
                "vals_index": 71.85,
                "finance_agent": 70.1,
                "legal_bench": 54.2,
                "tax_agent": 47.5,
                "vibe_code": 94.2,
                "cost_per_test_usd": 24.5,
            }
        ])
        self.assertGreaterEqual(len(merged), 139)
        self.assertEqual(merged[0]["vals_model_name"], "Claude Fable 5.2 (Max)")

    def test_arena_hf_dataset_pagination_category_filter_and_bounds(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            adapter = ArenaFetcher(raw_dir=Path(tmpdir), offline_mode=False)

            def fake_json(url: str, headers: dict | None = None):
                if "api.wulong.dev" in url or "oolong-tea-2026" in url:
                    raise RuntimeError("Upstream mirror down")
                if "config=text" in url and "offset=0" in url:
                    return {
                        "num_rows_total": 102,
                        "rows": [
                            {"row": {"model_name": "gemini-4-hydrogen", "organization": "google", "license": "Proprietary", "category": "overall", "rating": 1495.4, "rating_lower": 1488.0, "rating_upper": 1502.0, "vote_count": 12450}}
                            for _ in range(100)
                        ],
                    }
                if "config=text" in url and "offset=100" in url:
                    return {
                        "num_rows_total": 102,
                        "rows": [
                            {"row": {"model_name": "gemini-4-hydrogen", "organization": "google", "category": "coding", "rating": 1520.2, "vote_count": 4200}},
                            {"row": {"model_name": "non-elo-ips-row", "organization": "openai", "category": "overall", "rating": 0.42, "vote_count": 300}},
                        ],
                    }
                if "config=vision" in url:
                    return {
                        "num_rows_total": 1,
                        "rows": [
                            {"row": {"model_name": "gemini-4-hydrogen", "organization": "google", "category": "overall", "rating": 1475.1, "vote_count": 3100}},
                        ],
                    }
                raise AssertionError(f"Unexpected URL {url}")

            with patch.object(adapter, "request_json", side_effect=fake_json):
                models = adapter.fetch_live_models()

            self.assertEqual(len(models), 1)
            m = models[0]
            self.assertEqual(m["arena_model_id"], "gemini-4-hydrogen")
            self.assertEqual(m["text_elo"], 1495)
            self.assertEqual(m["text_ci_lower"], 1488)
            self.assertEqual(m["text_ci_upper"], 1502)
            self.assertEqual(m["coding_elo"], 1520)
            self.assertEqual(m["vision_elo"], 1475)
            self.assertEqual(m["votes"], 12450)

    def test_arena_github_archive_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            adapter = ArenaFetcher(raw_dir=Path(tmpdir), offline_mode=False)

            def fake_json(url: str, headers: dict | None = None):
                if "api.wulong.dev" in url:
                    raise RuntimeError("Down")
                if url.endswith("/latest.json"):
                    return {"date": "2026-11-12"}
                if url.endswith("/2026-11-12/text.json"):
                    return {"models": [{"model": "claude-fable-5-2", "vendor": "anthropic", "license": "Proprietary", "score": 1510.0, "ci": 5, "votes": 9000}]}
                if url.endswith("/2026-11-12/code.json"):
                    return {"models": [{"model": "claude-fable-5-2", "score": 1545.0}]}
                if url.endswith("/2026-11-12/vision.json"):
                    return {"models": [{"model": "claude-fable-5-2", "score": 1480.0}]}
                raise RuntimeError("404")

            with patch.object(adapter, "request_json", side_effect=fake_json):
                models = adapter.fetch_live_models()

            self.assertEqual(len(models), 1)
            self.assertEqual(models[0]["coding_elo"], 1545)
            self.assertEqual(models[0]["vision_elo"], 1480)

    def test_epoch_csv_fallback_updates_release_extra_meta(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            adapter = EpochFetcher(raw_dir=Path(tmpdir), offline_mode=False)

            def fake_text(url: str, headers: dict | None = None, accept: str = "*/*"):
                if url.endswith("/eci_scores.csv"):
                    return (
                        "Model,Display name,Organization,date,eci,eci_ci_low,eci_ci_high,Accessibility group\n"
                        "future-model-x,Future Model X,OpenAI,2026-11-06,162.5,160.1,164.9,Proprietary\n"
                    )
                if url.endswith("/edi_scores.csv"):
                    return (
                        "benchmark_name,is_anchor,benchmark_release_date,edi,estimated_slope_scaled\n"
                        "FrontierCode,false,2026-01-01,150.0,0.12\n"
                        "GPQA diamond,false,2025-01-01,140.0,0.10\n"
                    )
                if url.endswith("/processed_data_for_eci.csv"):
                    return (
                        "Model,benchmark,performance\n"
                        "future-model-x,FrontierCode,0.82\n"
                        "future-model-x,GPQA diamond,0.90\n"
                    )
                raise RuntimeError(f"404 {url}")

            with patch.object(adapter, "_fetch_from_zip", side_effect=RuntimeError("zip down")), patch.object(
                adapter, "request_text", side_effect=fake_text
            ):
                snap = adapter.run()

            self.assertEqual(snap["fetch_status"], "live")
            self.assertEqual(snap["release"], "2026-11-06")
            self.assertEqual(len(snap["models"]), 1)
            self.assertEqual(snap["models"][0]["epoch_model_name"], "Future Model X")
            self.assertEqual(snap["models"][0]["provider"], "OpenAI")
            self.assertEqual(snap["models"][0]["eci"], 162.5)
            self.assertIsNotNone(snap["models"][0]["coding_eci"])
            self.assertIsNotNone(snap["models"][0]["reasoning_eci"])

    def test_aa_scrape_handles_missing_cost_and_speed_without_fabrication(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            adapter = ArtificialAnalysisFetcher(raw_dir=Path(tmpdir), offline_mode=False)
            sample_html = """
            <table>
              <tr><th>Model</th><th>Context Window</th><th>Creator</th><th>Artificial Analysis Intelligence Index</th><th>Price</th></tr>
              <tr><td><a href="/models/nanbeige4-3-33b">Nanbeige4.3-33B</a></td><td>524k</td><td>Nanbeige</td><td>34.0%</td><td>--</td></tr>
              <tr><td><a href="/models/solar-pro4">Solar Pro 4</a></td><td>512k</td><td>Upstage</td><td>31.2%</td><td>$0.96</td></tr>
            </table>
            """
            with patch.object(adapter, "request_text", return_value=sample_html):
                parsed = adapter._scrape_public_leaderboard()

            self.assertEqual(len(parsed), 2)
            unpriced = parsed[0]
            self.assertEqual(unpriced["model_name"], "Nanbeige4.3-33B")
            self.assertEqual(unpriced["aa_slug"], "nanbeige4-3-33b")
            self.assertEqual(unpriced["context_window"], 524000)
            self.assertIsNone(unpriced["blended_price_per_1m"])
            self.assertIsNone(unpriced["input_price_per_1m"])
            self.assertIsNone(unpriced["output_price_per_1m"])
            self.assertIsNone(unpriced["output_tokens_per_second"])
            self.assertIsNone(unpriced["ttft_seconds"])

            priced = parsed[1]
            self.assertEqual(priced["aa_slug"], "solar-pro4")
            self.assertAlmostEqual(priced["blended_price_per_1m"], 0.576, places=3)
            self.assertIsNone(priced["output_tokens_per_second"])

    def test_merge_with_lkg_preserves_first_seen_and_enriched_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            adapter = EpochFetcher(raw_dir=Path(tmpdir), offline_mode=False)
            adapter.latest_path.write_text(
                json.dumps({
                    "fetched_at": "2026-12-01T00:00:00Z",
                    "models": [
                        {
                            "epoch_model_name": "GLM-5.2",
                            "display_name": "GLM-5.2",
                            "provider": "Z.AI",
                            "first_seen": "2026-11-28",
                            "release_date": "2026-06-16",
                            "open_weights": True,
                            "license": "MIT",
                            "context_window": 1000000,
                            "eci": 152.0,
                        }
                    ],
                }),
                encoding="utf-8",
            )
            merged = adapter.merge_with_lkg([
                {
                    "epoch_model_name": "GLM-5.2",
                    "display_name": "GLM-5.2",
                    "provider": "Unknown",
                    "eci": 154.5,
                },
                {
                    "epoch_model_name": "Brand New Model",
                    "display_name": "Brand New Model",
                    "provider": "Unknown",
                    "eci": 160.0,
                },
            ])
            by_key = {m["epoch_model_name"]: m for m in merged}
            self.assertEqual(by_key["GLM-5.2"]["first_seen"], "2026-11-28")
            self.assertEqual(by_key["GLM-5.2"]["release_date"], "2026-06-16")
            self.assertTrue(by_key["GLM-5.2"]["open_weights"])
            self.assertEqual(by_key["GLM-5.2"]["license"], "MIT")
            self.assertEqual(by_key["GLM-5.2"]["context_window"], 1000000)
            self.assertEqual(by_key["GLM-5.2"]["display_name"], "GLM-5.2")
            self.assertEqual(by_key["GLM-5.2"]["provider"], "Z.AI")
            self.assertEqual(by_key["GLM-5.2"]["eci"], 154.5)
            self.assertIn("first_seen", by_key["Brand New Model"])

    def test_metadata_enricher_header_vs_faq_variant_guard_and_live_run(self) -> None:
        # 1. Strict variant matching blocks Mini/8B/GGUF collisions
        self.assertFalse(is_compatible_variant_match("Apodex 1.1", "apodex/Apodex-1.1-Mini"))
        self.assertFalse(is_compatible_variant_match("Granite 4.2 3B", "ibm-granite/granite-4.2-8b"))
        self.assertFalse(is_compatible_variant_match("Qwen3.6-27B", "Qwen/Qwen3.6-27B-GGUF"))
        self.assertFalse(is_compatible_variant_match("Kimi K2.7 Code", "moonshotai/Kimi-K2.7"))
        self.assertTrue(is_compatible_variant_match("Qwen3.6-27B", "Qwen/Qwen3.6-27B"))
        self.assertTrue(is_compatible_variant_match("Nemotron 3.5 Lightning", "nvidia/NVIDIA-Nemotron-3.5-Lightning"))

        # 2. AA header month supersedes later FAQ benchmark addition date
        jt_html = """
        <div>JT-4.1 Flash 236B A21B · Released July 2026 · Proprietary model</div>
        <p>JT-4.1 Flash 236B A21B was released on Nov 11, 2026 with a 262k context window.</p>
        """
        aa_parsed = parse_aa_model_page(jt_html)
        self.assertEqual(aa_parsed["header_ym"], "2026-07")
        self.assertTrue(aa_parsed["faq_superseded"])
        self.assertEqual(aa_parsed["release_date"], "2026-07-01")
        self.assertFalse(aa_parsed["open_weights"])
        rec = reconcile_enriched_metadata("JT-4.1 Flash 236B A21B", aa_meta=aa_parsed, or_meta={"release_date": "2026-07-09"})
        self.assertEqual(rec["release_date"], "2026-07-09")

        # 3. End-to-end mocked enrich_snapshots updates new/unverified entries while skipping curated ones
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            raw_dir = tmp / "raw"
            aliases_copy = tmp / "model_aliases.json"
            shutil.copy2(ALIASES_PATH, aliases_copy)
            for src in ("artificial_analysis", "epoch", "arena", "vals"):
                (raw_dir / src).mkdir(parents=True, exist_ok=True)
                (raw_dir / src / "latest.json").write_text(json.dumps({"fetched_at": "2026-12-01T00:00:00Z", "models": []}))

            (raw_dir / "artificial_analysis" / "latest.json").write_text(json.dumps({
                "fetched_at": "2026-12-01T00:00:00Z",
                "models": [
                    {
                        "model_name": "FutureOpen 7B",
                        "provider": "Upstage",
                        "aa_slug": "futureopen-7b",
                        "context_window": 128000,
                        "open_weights": False,
                        "intelligence_index": 40.0,
                    }
                ],
            }))

            def fake_json(url: str, headers: dict | None = None, timeout: float = 10.0):
                if "openrouter.ai" in url:
                    return {
                        "data": [
                            {
                                "id": "upstage/futureopen-7b",
                                "name": "FutureOpen 7B",
                                "created": 1785456000,
                                "context_length": 262144,
                                "hugging_face_id": "upstage/FutureOpen-7B",
                            }
                        ]
                    }
                if "huggingface.co/api/models/upstage" in url:
                    return {
                        "id": "upstage/FutureOpen-7B",
                        "createdAt": "2026-07-31T08:00:00.000Z",
                        "tags": ["license:apache-2.0"],
                    }
                return []

            def fake_text(url: str, headers: dict | None = None, timeout: float = 10.0):
                return "<p>FutureOpen 7B Released July 2026. Open weights model released under the Apache 2.0 license.</p>"

            with patch("scripts.ingest.metadata_enricher._http_get_json", side_effect=fake_json), patch(
                "scripts.ingest.metadata_enricher._http_get_text", side_effect=fake_text
            ):
                res = enrich_snapshots(raw_dir=raw_dir, aliases_path=aliases_copy, offline_mode=False)

            self.assertEqual(res["enriched_count"], 1)
            updated = json.loads((raw_dir / "artificial_analysis" / "latest.json").read_text())["models"][0]
            self.assertEqual(updated["release_date"], "2026-07-31")
            self.assertTrue(updated["open_weights"])
            self.assertEqual(updated["license"], "Apache-2.0")
            self.assertEqual(updated["context_window"], 262144)

    def test_aa_scrape_handles_two_row_group_headers_and_doubled_creators(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            adapter = ArtificialAnalysisFetcher(raw_dir=Path(tmpdir), offline_mode=False)
            aa_two_row_html = """
            <table>
              <thead>
                <tr><th>Features</th><th>Intelligence</th><th>Price</th><th>Speed</th><th>Latency</th></tr>
                <tr>
                  <th>Model</th><th>Context Window</th><th>Creator</th>
                  <th>Artificial Analysis Intelligence Index</th><th>Cost per TaskUSD</th>
                  <th>Time per TaskMinutes</th><th>First AnswerToken (s)</th><th>Further Analysis</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td>Claude Fable 5.2 (max)</td><td>1M</td><td>Anthropic Anthropic</td>
                  <td>65</td><td>$26.54</td><td>46.8</td><td>267.23</td>
                  <td><a href="/models/claude-fable-5-2-max">Model</a> · <a href="/models/claude-fable-5-2-max/providers">Providers</a></td>
                </tr>
                <tr>
                  <td>Grok 4.7 (xhigh)</td><td>500k</td><td>SpaceXAI SpaceXAI</td>
                  <td>35</td><td>$7.77</td><td>27.0</td><td>58.37</td>
                  <td><a href="/models/grok-4-7-xhigh">Model</a></td>
                </tr>
                <tr>
                  <td>GLM-5.3 (max)</td><td>1M</td><td>Z AI Z AI</td>
                  <td>32</td><td>$5.01</td><td>27.7</td><td>63.55</td>
                  <td><a href="/models/glm-5-3-max">Model</a></td>
                </tr>
                <tr>
                  <td>K2 Horizon 375B A23B</td><td>524k</td><td>Institute of Foundation Models Institute of Foundation Models</td>
                  <td>18</td><td>$0.00</td><td>4.8</td><td>15.96</td>
                  <td><a href="/models/k2-horizon-375b-a23b">Model</a></td>
                </tr>
                <tr>
                  <td>Muse Wonder Full (max)</td><td>1M</td><td>Meta Meta</td>
                  <td>50</td><td>--</td><td>--</td><td>--</td>
                  <td><a href="/models/muse-wonder-full-max">Model</a></td>
                </tr>
                <tr>
                  <td>JT-35B-Flash</td><td>256k</td><td>China Mobile China Mobile</td>
                  <td>--</td><td>--</td><td>--</td><td>--</td>
                  <td><a href="/models/jt-35b-flash">Model</a></td>
                </tr>
              </tbody>
            </table>
            """
            with patch.object(adapter, "request_text", return_value=aa_two_row_html):
                parsed = adapter._scrape_public_leaderboard()

            self.assertEqual(len(parsed), 5)
            by_name = {m["model_name"]: m for m in parsed}

            fable = by_name["Claude Fable 5.2 (max)"]
            self.assertEqual(fable["provider"], "Anthropic")
            self.assertEqual(fable["context_window"], 1_000_000)
            self.assertEqual(fable["intelligence_index"], 65.0)
            self.assertEqual(fable["aa_slug"], "claude-fable-5-2-max")
            # Time per TaskMinutes (46.8) must NEVER be misread as output_tokens_per_second
            self.assertIsNone(fable["output_tokens_per_second"])
            self.assertEqual(fable["ttft_seconds"], 267.23)

            grok = by_name["Grok 4.7 (xhigh)"]
            self.assertEqual(grok["provider"], "SpaceXAI")
            self.assertEqual(grok["context_window"], 500_000)

            glm = by_name["GLM-5.3 (max)"]
            self.assertEqual(glm["provider"], "Z AI")

            k2 = by_name["K2 Horizon 375B A23B"]
            self.assertEqual(k2["provider"], "Institute of Foundation Models")
            self.assertEqual(k2["context_window"], 524_000)
            self.assertEqual(k2["blended_price_per_1m"], 0.05)

            muse = by_name["Muse Wonder Full (max)"]
            self.assertIsNone(muse["blended_price_per_1m"])
            self.assertIsNone(muse["ttft_seconds"])

    def test_scraped_aa_summary_never_overwrites_existing_api_telemetry(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            adapter = ArtificialAnalysisFetcher(raw_dir=Path(tmpdir), offline_mode=False)
            adapter.latest_path.write_text(
                json.dumps({
                    "fetched_at": "2026-11-12T00:00:00Z",
                    "models": [
                        {
                            "model_name": "GPT-6 Astra (Max)",
                            "provider": "OpenAI",
                            "context_window": 1000000,
                            "intelligence_index": 57.0,
                            "coding_index": 61.0,
                            "math_index": 70.0,
                            "input_price_per_1m": 15.0,
                            "output_price_per_1m": 42.5,
                            "blended_price_per_1m": 21.88,
                            "output_tokens_per_second": 76.0,
                            "ttft_seconds": 1.45,
                            "release_date": "2026-10-08",
                        },
                        {
                            "model_name": "Gemini 4 Hydrogen (xhigh)",
                            "provider": "Google",
                            "context_window": 1000000,
                            "intelligence_index": 54.0,
                            "coding_index": 60.48,
                            "math_index": 66.96,
                            "input_price_per_1m": 0.948,
                            "output_price_per_1m": 4.74,
                            "blended_price_per_1m": 1.896,
                            "output_tokens_per_second": None,
                            "ttft_seconds": None,
                            "release_date": "2026-11-12",
                        },
                    ],
                }),
                encoding="utf-8",
            )
            merged = adapter.merge_with_lkg([
                {
                    "model_name": "GPT-6 Astra (max)",
                    "provider": "OpenAI",
                    "context_window": 1000000,
                    "intelligence_index": 57.0,
                    "input_price_per_1m": 1.872,
                    "output_price_per_1m": 9.36,
                    "blended_price_per_1m": 3.744,
                    "output_tokens_per_second": None,
                    "ttft_seconds": 228.86,
                    "aa_slug": "gpt-6-astra-max",
                    "_scraped_summary": True,
                },
                {
                    "model_name": "Gemini 4 Hydrogen (xhigh)",
                    "provider": "Google",
                    "context_window": 1000000,
                    "intelligence_index": 54.0,
                    "input_price_per_1m": 0.948,
                    "output_price_per_1m": 4.74,
                    "blended_price_per_1m": 1.896,
                    "output_tokens_per_second": None,
                    "ttft_seconds": 40.55,
                    "aa_slug": "gemini-4-hydrogen-xhigh",
                    "_scraped_summary": True,
                },
            ])
            by_name = {m["model_name"]: m for m in merged}
            astra = by_name["GPT-6 Astra (Max)"]
            self.assertEqual(astra["blended_price_per_1m"], 21.88)
            self.assertEqual(astra["output_tokens_per_second"], 76.0)
            self.assertEqual(astra["ttft_seconds"], 1.45)
            self.assertEqual(astra["aa_slug"], "gpt-6-astra-max")

            hydrogen = by_name["Gemini 4 Hydrogen (xhigh)"]
            self.assertEqual(hydrogen["blended_price_per_1m"], 1.896)
            self.assertIsNone(hydrogen["output_tokens_per_second"])
            self.assertEqual(hydrogen["ttft_seconds"], 40.55)

    def test_arena_hf_dataset_filters_historical_backlog_and_keeps_tracked_models(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            adapter = ArenaFetcher(raw_dir=Path(tmpdir), offline_mode=False)
            adapter.latest_path.write_text(
                json.dumps({
                    "fetched_at": "2026-11-12T00:00:00Z",
                    "models": [{"arena_model_id": "meta-llama-3-1-405b-instruct-202610", "display_name": "Llama 3.1 405B", "text_elo": 1284}],
                }),
                encoding="utf-8",
            )

            rows: list[dict] = [
                # Curated/tracked lower-Elo model must always be preserved
                {"row": {"model_name": "llama-3.1-405b-instruct", "organization": "Meta", "category": "overall", "rating": 1284.0, "rank": 210}},
                # Stealth row should be excluded
                {"row": {"model_name": "anonymous-mystery-bot", "organization": "Stealth", "category": "overall", "rating": 1510.0, "rank": 1}},
                # Historical 2023/2024 models should be filtered even with higher votes
                {"row": {"model_name": "gpt-4-turbo-2024-04-09", "organization": "OpenAI", "category": "overall", "rating": 1355.0, "rank": 140}},
            ]
            # 8 recent high-Elo top-160 challengers
            for i in range(8):
                rows.append({"row": {"model_name": f"challenger-2026-{i}", "organization": "Cohere", "category": "overall", "rating": 1450.0 - i, "rank": i + 10}})
            # 220 low-Elo historical backlog rows (rank > 160 & elo < 1350)
            for i in range(220):
                rows.append({"row": {"model_name": f"old-chatbot-{i}", "organization": "LMSYS", "category": "overall", "rating": 1250.0 - (i * 0.5), "rank": 170 + i}})

            all_rows = rows
            def fake_paginated_json(url: str, headers: dict | None = None):
                if "api.wulong.dev" in url or "oolong-tea-2026" in url:
                    raise RuntimeError("Mirror down")
                if "config=text" in url:
                    if "offset=0" in url:
                        return {"num_rows_total": len(all_rows), "rows": all_rows[:100]}
                    if "offset=100" in url:
                        return {"num_rows_total": len(all_rows), "rows": all_rows[100:200]}
                    if "offset=200" in url:
                        return {"num_rows_total": len(all_rows), "rows": all_rows[200:]}
                return {"num_rows_total": 0, "rows": []}

            with patch.object(adapter, "request_json", side_effect=fake_paginated_json):
                models = adapter.fetch_live_models()

            ids = {m["arena_model_id"] for m in models}
            self.assertIn("llama-3.1-405b-instruct", ids)
            for i in range(8):
                self.assertIn(f"challenger-2026-{i}", ids)
            self.assertNotIn("gpt-4-turbo-2024-04-09", ids)
            self.assertNotIn("anonymous-mystery-bot", ids)
            self.assertEqual(len(ids), 9)

    def test_metadata_enricher_blocks_closed_lab_unlinked_hf_and_low_download_spam(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            raw_dir = tmp / "raw"
            aliases_copy = tmp / "model_aliases.json"
            shutil.copy2(ALIASES_PATH, aliases_copy)
            for src in ("artificial_analysis", "epoch", "arena", "vals"):
                (raw_dir / src).mkdir(parents=True, exist_ok=True)
                (raw_dir / src / "latest.json").write_text(json.dumps({"fetched_at": "2026-12-01T00:00:00Z", "models": []}))

            (raw_dir / "arena" / "latest.json").write_text(json.dumps({
                "fetched_at": "2026-12-01T00:00:00Z",
                "models": [
                    {"arena_model_id": "claude-future-9", "display_name": "Claude Future 9", "organization": "Anthropic"},
                    {"arena_model_id": "spam-open-7b", "display_name": "Spam Open 7B", "organization": "Upstage"},
                ],
            }))

            def fake_json(url: str, headers: dict | None = None, timeout: float = 10.0):
                if "openrouter.ai" in url:
                    return {"data": []}
                if "huggingface.co/api/models?search=" in url:
                    if "claude" in url.lower():
                        return [{"id": "fake/Claude-Future-9", "downloads": 5000, "createdAt": "2026-12-01T00:00:00Z", "tags": ["license:mit"]}]
                    if "spam" in url.lower():
                        return [{"id": "fake/Spam-Open-7B", "downloads": 3, "createdAt": "2026-12-01T00:00:00Z", "tags": ["license:apache-2.0"]}]
                return []

            with patch("scripts.ingest.metadata_enricher._http_get_json", side_effect=fake_json):
                res = enrich_snapshots(raw_dir=raw_dir, aliases_path=aliases_copy, offline_mode=False)

            self.assertEqual(res["enriched_count"], 0)
            arena_models = json.loads((raw_dir / "arena" / "latest.json").read_text())["models"]
            self.assertFalse(arena_models[0].get("open_weights", False))
            self.assertIsNone(arena_models[0].get("license"))
            self.assertFalse(arena_models[1].get("open_weights", False))
            self.assertIsNone(arena_models[1].get("license"))

    def test_variant_matching_and_enricher_collision_guards(self) -> None:
        # Cross-variant collisions blocked
        blocked = [
            ("Claude Haiku 4.5", "anthropic/claude-opus-4.5"),
            ("Claude Opus 4.6", "anthropic/claude-sonnet-4.6"),
            ("Claude Fable 5 (High)", "anthropic/claude-opus-5"),
            ("Gemini 3 Pro", "google/gemini-3-pro-image"),
            ("Gemini 3.1 Pro Preview", "google/gemini-3.1-pro-preview-customtools"),
            ("Muse Spark", "meta/muse-spark-open"),
            ("Muse Spark 1.2 (xHigh)", "meta/muse-spark-1.2-contributor"),
            ("Qwen3.5-Max-Preview", "qwen/qwen3.5-plus-20260420"),
            ("Qwen3.6-Max-Preview", "qwen/qwen3.6-plus"),
        ]
        for q, c in blocked:
            self.assertFalse(is_compatible_variant_match(q, c), f"Should block {q!r} vs {c!r}")

        self.assertFalse(
            is_compatible_variant_match("GPT-5.2 Chat (20260210)", "openai/gpt-5.2-chat-20251210", match_checkpoint_mmdd=True)
        )

        # Valid vendor/HF slug matches preserved
        allowed = [
            ("DeepSeek-V4.1-Flash-20260910 (Max)", "deepseek-ai/DeepSeek-V4.1-Flash"),
            ("DeepSeek-V4-Pro (High, 20260813)", "deepseek-ai/DeepSeek-V4-Pro-0813"),
            ("NVIDIA Nemotron 3.5 Lightning", "nvidia/NVIDIA-Nemotron-3.5-Lightning"),
            ("Nemotron 3.5 Lightning", "nvidia/NVIDIA-Nemotron-3.5-Lightning"),
        ]
        for q, c in allowed:
            self.assertTrue(is_compatible_variant_match(q, c, match_checkpoint_mmdd=True), f"Should allow {q!r} vs {c!r}")

        # OpenRouter candidate scoring & explicit checkpoint protection
        or_catalog = [
            {"id": "openai/gpt-5.2-chat", "name": "OpenAI: GPT-5.2 Chat", "created": 1765324800, "context_length": 128000},
            {"id": "deepseek/deepseek-v4-pro", "name": "DeepSeek: DeepSeek V4 Pro", "created": 1776816000, "context_length": 1048576, "hugging_face_id": "deepseek-ai/DeepSeek-V4-Pro"},
            {"id": "deepseek/deepseek-v4-pro-0813:batch", "name": "DeepSeek: DeepSeek V4 Pro 0813 (batch)", "created": 1786492800, "context_length": 1048576},
            {"id": "deepseek/deepseek-v4-pro-0813", "name": "DeepSeek: DeepSeek V4 Pro 0813", "created": 1786492800, "context_length": 1048576, "hugging_face_id": "deepseek-ai/DeepSeek-V4-Pro-0813"},
            {"id": "openai/gpt-5.5", "name": "OpenAI: GPT-5.5", "created": 1777000000, "context_length": 1050000},
        ]
        gpt_52 = match_openrouter_model("GPT-5.2 Chat (20260210)", or_catalog)
        self.assertIsNotNone(gpt_52)
        self.assertEqual(gpt_52["release_date"], "2026-02-10")

        ds_pro = match_openrouter_model("DeepSeek-V4-Pro (High, 20260813)", or_catalog)
        self.assertIsNotNone(ds_pro)
        self.assertEqual(ds_pro["openrouter_id"], "deepseek/deepseek-v4-pro-0813")
        self.assertEqual(ds_pro["hugging_face_id"], "deepseek-ai/DeepSeek-V4-Pro-0813")

        gpt_55 = match_openrouter_model("GPT-5.5 Instant", or_catalog)
        self.assertIsNotNone(gpt_55)
        self.assertEqual(gpt_55["openrouter_id"], "openai/gpt-5.5")

        # AA SSR sidebar HF link pollution blocked when query_name is passed
        aa_html = """
        <html><head><title>Claude Opus 4.6 - Intelligence, Price & Benchmarks</title></head>
        <body>
          <aside><a href="https://huggingface.co/zai-org/GLM-4.5">GLM-4.5</a></aside>
          <p>Claude Opus 4.6 · Released February 2026 · Proprietary model</p>
        </body></html>
        """
        parsed = parse_aa_model_page(aa_html, query_name="Claude Opus 4.6")
        self.assertEqual(parsed["page_title"], "Claude Opus 4.6")
        self.assertIsNone(parsed["hugging_face_id"])
        self.assertFalse(parsed["open_weights"])

        # Derived AA SSR slug fallback populates valid matching page title and rejects mismatched ones
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            raw_dir = tmp / "raw"
            aliases_copy = tmp / "model_aliases.json"
            shutil.copy2(ALIASES_PATH, aliases_copy)
            raw_aliases = json.loads(aliases_copy.read_text(encoding="utf-8"))
            raw_aliases["models"] = [m for m in raw_aliases["models"] if not m.get("auto_promoted")]
            aliases_copy.write_text(json.dumps(raw_aliases, indent=2) + "\n", encoding="utf-8")
            for src in ("artificial_analysis", "epoch", "arena", "vals"):
                (raw_dir / src).mkdir(parents=True, exist_ok=True)
                (raw_dir / src / "latest.json").write_text(json.dumps({"fetched_at": "2026-12-01T00:00:00Z", "models": []}))
            (raw_dir / "arena" / "latest.json").write_text(json.dumps({
                "fetched_at": "2026-12-01T00:00:00Z",
                "models": [{"arena_model_id": "Muse Spark Test", "display_name": "Muse Spark Test", "organization": "Meta"}],
            }))

            def fake_json(url: str, headers: dict | None = None, timeout: float = 10.0):
                return {"data": []} if "openrouter.ai" in url else []

            def fake_text(url: str, headers: dict | None = None, timeout: float = 10.0):
                return "<html><head><title>Muse Spark Test - Artificial Analysis</title></head><body><p>Muse Spark Test was released on Apr 8, 2026. Proprietary model.</p></body></html>"

            with patch("scripts.ingest.metadata_enricher._http_get_json", side_effect=fake_json), patch(
                "scripts.ingest.metadata_enricher._http_get_text", side_effect=fake_text
            ):
                res = enrich_snapshots(raw_dir=raw_dir, aliases_path=aliases_copy, offline_mode=False)

            self.assertEqual(res["enriched_count"], 1)
            item = json.loads((raw_dir / "arena" / "latest.json").read_text())["models"][0]
            self.assertEqual(item["release_date"], "2026-04-08")
            self.assertEqual(item["license"], "Proprietary")
            self.assertFalse(item.get("open_weights", False))

        # Mismatched AA page <title> must be rejected during derived SSR slug fallback
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            raw_dir = tmp / "raw"
            aliases_copy = tmp / "model_aliases.json"
            shutil.copy2(ALIASES_PATH, aliases_copy)
            raw_aliases = json.loads(aliases_copy.read_text(encoding="utf-8"))
            raw_aliases["models"] = [m for m in raw_aliases["models"] if not m.get("auto_promoted")]
            aliases_copy.write_text(json.dumps(raw_aliases, indent=2) + "\n", encoding="utf-8")
            for src in ("artificial_analysis", "epoch", "arena", "vals"):
                (raw_dir / src).mkdir(parents=True, exist_ok=True)
                (raw_dir / src / "latest.json").write_text(json.dumps({"fetched_at": "2026-12-01T00:00:00Z", "models": []}))
            (raw_dir / "arena" / "latest.json").write_text(json.dumps({
                "fetched_at": "2026-12-01T00:00:00Z",
                "models": [{"arena_model_id": "Muse Spark Test", "display_name": "Muse Spark Test", "organization": "Meta"}],
            }))

            with patch("scripts.ingest.metadata_enricher._http_get_json", side_effect=lambda u, **kw: {"data": []} if "openrouter.ai" in u else []), patch(
                "scripts.ingest.metadata_enricher._http_get_text",
                return_value="<html><head><title>Muse Spark Open - Artificial Analysis</title></head><body><p>Muse Spark Open was released on Oct 15, 2026.</p></body></html>",
            ):
                res = enrich_snapshots(raw_dir=raw_dir, aliases_path=aliases_copy, offline_mode=False)
            self.assertEqual(res["enriched_count"], 0)

    def test_arena_pre2026_eviction_and_excluded_historical_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            adapter = ArenaFetcher(raw_dir=Path(tmpdir), offline_mode=False)
            # Pre-seed LKG with a known pre-2026 model lacking "2025" in its ID
            adapter.latest_path.write_text(
                json.dumps({
                    "fetched_at": "2026-11-12T00:00:00Z",
                    "models": [
                        {
                            "arena_model_id": "Gemini 3 Flash",
                            "display_name": "Gemini 3 Flash",
                            "organization": "Google",
                            "license": "Proprietary",
                            "release_date": "2025-12-17",
                            "text_elo": 1473,
                            "text_ci_lower": 1467,
                            "text_ci_upper": 1479,
                            "coding_elo": 1473,
                            "vision_elo": None,
                            "votes": 8000,
                        }
                    ],
                }),
                encoding="utf-8",
            )

            live_feed = [
                {"row": {"model_name": "claude-future-frontier", "organization": "Anthropic", "category": "overall", "rating": 1504.0, "rank": 1}},
                {"row": {"model_name": "Gemini 3 Flash", "organization": "Google", "category": "overall", "rating": 1473.0, "rank": 20}},
                {"row": {"model_name": "old-sub1470-bot", "organization": "LMSYS", "category": "overall", "rating": 1465.0, "rank": 35}},
            ]

            def fake_json(url: str, headers: dict | None = None):
                if "api.wulong.dev" in url or "oolong-tea-2026" in url:
                    raise RuntimeError("Mirror unavailable")
                if "config=text" in url and "offset=0" in url:
                    return {"num_rows_total": len(live_feed), "rows": live_feed}
                return {"num_rows_total": 0, "rows": []}

            with patch.object(adapter, "request_json", side_effect=fake_json):
                snap1 = adapter.run()

            ids1 = {m["arena_model_id"] for m in snap1["models"]}
            self.assertIn("claude-future-frontier", ids1)
            self.assertNotIn("Gemini 3 Flash", ids1)
            self.assertNotIn("old-sub1470-bot", ids1)
            self.assertIn("gemini 3 flash", snap1.get("excluded_historical_ids", []))

            # Second run must keep "Gemini 3 Flash" excluded permanently even though it stays top-20 in feed
            adapter2 = ArenaFetcher(raw_dir=Path(tmpdir), offline_mode=False)
            with patch.object(adapter2, "request_json", side_effect=fake_json):
                snap2 = adapter2.run()
            ids2 = {m["arena_model_id"] for m in snap2["models"]}
            self.assertNotIn("Gemini 3 Flash", ids2)
            self.assertIn("gemini 3 flash", snap2.get("excluded_historical_ids", []))

    def test_base_fetcher_fails_over_immediately_on_http_501(self) -> None:
        class DummyFetcher(BaseFetcher):
            source_key = "vals"
            source_name = "Dummy"
            source_url = "https://example.com"
            model_id_field = "vals_model_name"

            def fetch_live_models(self):
                return []

        with tempfile.TemporaryDirectory() as tmpdir:
            adapter = DummyFetcher(raw_dir=Path(tmpdir), offline_mode=False)
            err_501 = urllib.error.HTTPError("https://api.wulong.dev/test", 501, "Not Implemented", hdrs=None, fp=None)
            calls = 0

            def fake_urlopen(*args, **kwargs):
                nonlocal calls
                calls += 1
                raise err_501

            with patch("urllib.request.urlopen", side_effect=fake_urlopen), patch("time.sleep") as mock_sleep:
                with self.assertRaises(RuntimeError):
                    adapter.request_text("https://api.wulong.dev/test")

            self.assertEqual(calls, 1)
            mock_sleep.assert_not_called()

    def test_epoch_zip_paired_irt_effort_calibration_and_domains(self) -> None:
        import io
        import zipfile

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(
                "epoch_capabilities_index/eci_scores.csv",
                "Model,Display name,Organization,date,eci,eci_ci_low,eci_ci_high,Accessibility group\n"
                "future-model-z,Future Model Z,Google DeepMind,2026-11-06,168.0,165.0,171.0,Proprietary\n",
            )
            zf.writestr(
                "epoch_capabilities_index/edi_scores.csv",
                "benchmark_name,is_anchor,benchmark_release_date,edi,estimated_slope_scaled\n"
                "FrontierCode,false,2026-01-01,155.0,0.12\n"
                "GPQA diamond,false,2025-01-01,145.0,0.10\n"
                "FrontierMath-Tiers-1-3-v2-Private,false,2026-02-01,160.0,0.14\n",
            )
            zf.writestr(
                "epoch_capabilities_index/processed_data_for_eci.csv",
                "Model,benchmark,performance\n"
                "future-model-z,FrontierCode,0.88\n"
                "future-model-z,GPQA diamond,0.92\n"
                "future-model-z,FrontierMath-Tiers-1-3-v2-Private,0.80\n",
            )
            zf.writestr(
                "benchmark_metadata.csv",
                "benchmark,in_eci,source_file,score_column,scale,random_baseline,score_ceiling\n"
                "FrontierCode,true,frontiercode.csv,score,1.0,0.0,1.0\n"
                "GPQA diamond,true,gpqa_diamond.csv,score,1.0,0.0,1.0\n"
                "FrontierMath-Tiers-1-3-v2-Private,true,frontiermath.csv,score,1.0,0.0,1.0\n",
            )
            zf.writestr(
                "model_metadata.csv",
                "model_version,model_group\n"
                "future-model-z_xhigh,future-model-z\n"
                "future-model-z_low,future-model-z\n",
            )
            zf.writestr(
                "frontiercode.csv",
                "Model version,score\nfuture-model-z_xhigh,0.88\nfuture-model-z_low,0.52\n",
            )
            zf.writestr(
                "gpqa_diamond.csv",
                "Model version,score\nfuture-model-z_xhigh,0.92\nfuture-model-z_low,0.60\n",
            )
            zf.writestr(
                "frontiermath.csv",
                "Model version,score\nfuture-model-z_xhigh,0.80\nfuture-model-z_low,0.40\n",
            )
        zip_bytes = buf.getvalue()

        with tempfile.TemporaryDirectory() as tmpdir:
            adapter = EpochFetcher(raw_dir=Path(tmpdir), offline_mode=False)
            with patch.object(adapter, "request_bytes", return_value=zip_bytes):
                snap = adapter.run()

            self.assertEqual(snap["fetch_status"], "live")
            self.assertEqual(snap["release"], "2026-11-06")
            self.assertEqual(len(snap["models"]), 2)
            by_name = {m["epoch_model_name"]: m for m in snap["models"]}
            self.assertIn("Future Model Z (xHigh)", by_name)
            self.assertIn("Future Model Z (Low)", by_name)

            flag = by_name["Future Model Z (xHigh)"]
            low = by_name["Future Model Z (Low)"]
            self.assertEqual(flag["provider"], "Google")
            self.assertEqual(flag["eci"], 168.0)
            self.assertEqual(flag["eci_ci_low"], 165.0)
            self.assertEqual(flag["eci_ci_high"], 171.0)
            self.assertLess(low["eci"], flag["eci"])
            delta = low["eci"] - flag["eci"]
            self.assertAlmostEqual(low["eci_ci_low"] - flag["eci_ci_low"], delta, places=2)
            self.assertAlmostEqual(low["eci_ci_high"] - flag["eci_ci_high"], delta, places=2)
            for rec in (flag, low):
                self.assertIsNotNone(rec["coding_eci"])
                self.assertIsNotNone(rec["reasoning_eci"])
                self.assertIsNotNone(rec["math_eci"])
                self.assertNotIn("_synthetic_effort_variant", rec)

    def test_vals_table2_spacer_cells_and_subheader_filtered(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            adapter = ValsFetcher(raw_dir=Path(tmpdir), offline_mode=False)
            sample_html = """
            <table>
              <tr><th>Rank</th><th>Model</th><th>Accuracy</th><th>Cost</th></tr>
              <tr><td>1</td><td>Google Gemini 4 Hydrogen (xHigh)</td><td>68.49%</td><td>$9.84</td></tr>
            </table>
            <table>
              <tr><td></td><td>Finance Agent v2.1</td><td>EMB v1.1</td><td>Terminal-Bench 4</td><td>Vibe Code Bench v1.1</td><td>Code Migration v1.1</td><td>Legal Research</td><td>HLAB-Vals-1.1</td><td>Tax Agent</td><td>Vals Index</td></tr>
              <tr>
                <td>Google Gemini 4 Hydrogen (xHigh)</td>
                <td>65.1%</td><td>69.6%</td><td></td><td>59.7%</td><td>87.8%</td><td>85.7%</td><td></td><td>53.8%</td><td>74.0%</td><td></td><td>52.3%</td><td></td><td>68.49%</td>
              </tr>
            </table>
            """
            with patch.object(adapter, "request_text", return_value=sample_html):
                models = adapter.fetch_live_models()

            self.assertEqual(len(models), 1)
            m = models[0]
            self.assertEqual(m["vals_model_name"], "Google Gemini 4 Hydrogen (xHigh)")
            self.assertEqual(m["finance_agent"], 65.1)
            self.assertEqual(m["vibe_code"], 87.8)
            self.assertEqual(m["legal_bench"], 53.8)
            self.assertEqual(m["tax_agent"], 52.3)
            self.assertEqual(m["vals_index"], 68.49)
            self.assertEqual(m["cost_per_test_usd"], 9.84)

    def test_aa_scrape_missing_creator_column_and_default_fallback_suffix(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            adapter = ArtificialAnalysisFetcher(raw_dir=Path(tmpdir), offline_mode=False)
            sample_html = """
            <table>
              <tr><th>Model</th><th>Context Window</th><th>Cost per TaskUSD</th><th>Artificial Analysis Intelligence Index</th><th>PriceUSD/1M Tokens</th></tr>
              <tr><td><a href="/models/claude-fable-5-2-max">Claude Fable 5.2 Max, Default Fallback</a></td><td>1m</td><td>$450.00</td><td>58.0%</td><td>$30.00</td></tr>
            </table>
            """
            with patch.object(adapter, "request_text", return_value=sample_html):
                parsed = adapter._scrape_public_leaderboard()

            self.assertEqual(len(parsed), 1)
            m = parsed[0]
            self.assertEqual(m["model_name"], "Claude Fable 5.2 Max")
            self.assertEqual(m["provider"], "Unknown")

    def test_aa_scrape_recovers_creator_from_logos_and_creator_links_and_upgrades_lkg(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            adapter = ArtificialAnalysisFetcher(raw_dir=Path(tmpdir), offline_mode=False)
            sample_html = """
            <table>
              <tr><th>Model</th><th>Context Window</th><th>Artificial Analysis Intelligence Index</th><th>Price</th></tr>
              <tr>
                <td><img src="/logos/sk_telecom.svg" alt="SK Telecom logo"/> <a href="/models/a-x-k2">A.X-K2</a></td>
                <td>262k</td><td>9.0%</td><td>--</td>
              </tr>
              <tr>
                <td><a href="/models/creators/joy-ai"></a> <a href="/models/joyvl2_v27">JoyAI-VL-Preview</a></td>
                <td>1m</td><td>45.0%</td><td>--</td>
              </tr>
              <tr>
                <td><img src="/icons/info.svg" alt="info"/> <a href="/models/unattributed-model">Unattributed Model</a></td>
                <td>128k</td><td>12.0%</td><td>--</td>
              </tr>
            </table>
            """
            with patch.object(adapter, "request_text", return_value=sample_html):
                parsed = adapter._scrape_public_leaderboard()

            self.assertEqual(len(parsed), 3)
            by_name = {m["model_name"]: m for m in parsed}
            self.assertEqual(by_name["A.X-K2"]["provider"], "SK Telecom")
            self.assertEqual(by_name["A.X-K2"]["aa_slug"], "a-x-k2")
            self.assertEqual(by_name["JoyAI-VL-Preview"]["provider"], "Joy Future Academy")
            self.assertEqual(by_name["JoyAI-VL-Preview"]["aa_slug"], "joyvl2_v27")
            self.assertEqual(by_name["Unattributed Model"]["provider"], "Unknown")

            adapter.latest_path.write_text(
                json.dumps({
                    "fetched_at": "2026-11-17T00:00:00Z",
                    "models": [
                        {
                            "model_name": "A.X-K2",
                            "provider": "Unknown",
                            "context_window": 262000,
                            "intelligence_index": 9.0,
                            "aa_slug": "a-x-k2",
                        }
                    ],
                }),
                encoding="utf-8",
            )
            merged = adapter.merge_with_lkg([
                {
                    "model_name": "A.X-K2",
                    "provider": "SK Telecom",
                    "context_window": 262000,
                    "intelligence_index": 9.0,
                    "aa_slug": "a-x-k2",
                    "_scraped_summary": True,
                }
            ])
            self.assertEqual(merged[0]["provider"], "SK Telecom")

    def test_parse_aa_model_page_creator_license_specs_and_openrouter_provider(self) -> None:
        faq_html = """
        <html><head><title>A.X-K2 - Intelligence, Price & Benchmarks</title></head>
        <body>
          <div>SK Telecom logo SK Telecom • Open weights model • Released August 2026</div>
          <div>Technical Specifications · License Apache 2.0 · 262k context</div>
          <p>Who created A.X-K2? A.X-K2 was created by SK Telecom.</p>
        </body></html>
        """
        parsed_ax = parse_aa_model_page(faq_html, query_name="A.X-K2")
        self.assertEqual(parsed_ax["provider"], "SK Telecom")
        self.assertTrue(parsed_ax["open_weights"])
        self.assertEqual(parsed_ax["license"], "Apache-2.0")
        self.assertEqual(parsed_ax["context_window"], 262000)

        # Preserve dotted creator names (Z.AI) and normalize aliases (Reflection -> Reflection AI, Allen Institute for AI -> AllenAI)
        self.assertEqual(
            parse_aa_model_page("<p>GLM-5.2 was created by Z.AI.</p>")["provider"],
            "Z.AI",
        )
        self.assertEqual(
            parse_aa_model_page("<p>Beam 1.0 was created by Reflection, and was released on Oct 1, 2026.</p>")["provider"],
            "Reflection AI",
        )
        self.assertEqual(
            parse_aa_model_page("<p>OLMo 3 was created by Allen Institute for AI.</p>")["provider"],
            "AllenAI",
        )

        # Fallback extraction via meta description, header logo badge, and pre-aside creator link
        meta_html = """
        <html><head><meta content='FutureModel by FutureLab Z scores 52 on Artificial Analysis.' name='description'></head>
        <body><p>FutureModel · Proprietary model · Released Nov 18, 2026</p></body></html>
        """
        self.assertEqual(parse_aa_model_page(meta_html)["provider"], "FutureLab Z")

        badge_html = "<div>NewLab Corp logo NewLab Corp • Proprietary model • Released Nov 17, 2026</div>"
        parsed_badge = parse_aa_model_page(badge_html)
        self.assertEqual(parsed_badge["provider"], "NewLab Corp")
        self.assertEqual(parsed_badge["release_date"], "2026-11-17")

        link_html = """
        <div><a href="/models/creators/futurelab-z"><span>FutureLab Z</span></a></div>
        <aside><a href="/models/creators/wrong-sidebar">Wrong Sidebar</a></aside>
        """
        self.assertEqual(parse_aa_model_page(link_html)["provider"], "FutureLab Z")

        or_hit = match_openrouter_model(
            "GLM-5.3",
            [{"id": "zai-org/glm-5.3", "name": "Z.AI: GLM-5.3", "created": 1790000000, "context_length": 262144}],
        )
        self.assertIsNotNone(or_hit)
        self.assertEqual(or_hit["provider"], "Z.AI")

    def test_enrich_snapshots_recovers_unknown_provider_for_unseen_lab_and_skips_stealth(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            raw_dir = tmp / "raw"
            aliases_copy = tmp / "model_aliases.json"
            shutil.copy2(ALIASES_PATH, aliases_copy)
            for src in ("artificial_analysis", "epoch", "arena", "vals"):
                (raw_dir / src).mkdir(parents=True, exist_ok=True)
                (raw_dir / src / "latest.json").write_text(json.dumps({"fetched_at": "2026-11-18T00:00:00Z", "models": []}))

            (raw_dir / "artificial_analysis" / "latest.json").write_text(json.dumps({
                "fetched_at": "2026-11-18T00:00:00Z",
                "models": [
                    {
                        "model_name": "A.X-K2",
                        "provider": "Unknown",
                        "aa_slug": "a-x-k2",
                        "context_window": 262000,
                        "open_weights": False,
                        "intelligence_index": 9.0,
                    },
                    {
                        "model_name": "XenoBot-1",
                        "provider": "Unknown",
                        "aa_slug": "xenobot-1",
                        "context_window": 128000,
                        "open_weights": False,
                        "intelligence_index": 51.0,
                    },
                    {
                        "model_name": "AlreadyDatedModel-9",
                        "provider": "Unknown",
                        "release_date": "2026-11-18",
                        "metadata_verified": True,
                        "context_window": 262144,
                        "open_weights": False,
                        "intelligence_index": 49.0,
                    },
                ],
            }))
            (raw_dir / "arena" / "latest.json").write_text(json.dumps({
                "fetched_at": "2026-11-18T00:00:00Z",
                "models": [
                    {"arena_model_id": "stealth-nebula-test", "display_name": "stealth-nebula-test", "organization": "Stealth Lab"},
                ],
            }))

            def fake_json(url: str, headers: dict | None = None, timeout: float = 10.0):
                if "openrouter.ai" in url:
                    return {
                        "data": [
                            {
                                "id": "futurelab/alreadydatedmodel-9",
                                "name": "FutureLab Z: AlreadyDatedModel-9",
                                "created": 1795000000,
                                "context_length": 262144,
                            }
                        ]
                    }
                return []

            def fake_text(url: str, headers: dict | None = None, timeout: float = 10.0):
                if url.endswith("/models/a-x-k2"):
                    return (
                        "<html><head><title>A.X-K2 - Artificial Analysis</title></head>"
                        "<body><p>SK Telecom logo SK Telecom • Open weights model • Released August 2026.</p>"
                        "<p>Technical Specifications · License Apache 2.0 · 262k context</p>"
                        "<p>A.X-K2 was created by SK Telecom. A.X-K2 was released on Aug 5, 2026.</p></body></html>"
                    )
                if url.endswith("/models/xenobot-1"):
                    return (
                        "<html><head><title>XenoBot-1 - Artificial Analysis</title></head>"
                        "<body><p>XenoBot-1 was created by FutureLab Z. Proprietary model released on Nov 18, 2026. 1m context window.</p></body></html>"
                    )
                raise RuntimeError(f"Unexpected URL {url}")

            with patch("scripts.ingest.metadata_enricher._http_get_json", side_effect=fake_json), patch(
                "scripts.ingest.metadata_enricher._http_get_text", side_effect=fake_text
            ):
                res = enrich_snapshots(raw_dir=raw_dir, aliases_path=aliases_copy, offline_mode=False)

            self.assertEqual(res["enriched_count"], 3)
            aa_models = {
                m["model_name"]: m
                for m in json.loads((raw_dir / "artificial_analysis" / "latest.json").read_text())["models"]
            }
            ax = aa_models["A.X-K2"]
            self.assertEqual(ax["provider"], "SK Telecom")
            self.assertEqual(ax["release_date"], "2026-08-05")
            self.assertTrue(ax["open_weights"])
            self.assertEqual(ax["license"], "Apache-2.0")

            xeno = aa_models["XenoBot-1"]
            self.assertEqual(xeno["provider"], "FutureLab Z")
            self.assertEqual(xeno["release_date"], "2026-11-18")
            self.assertEqual(xeno["license"], "Proprietary")
            self.assertEqual(xeno["context_window"], 1_000_000)

            dated = aa_models["AlreadyDatedModel-9"]
            self.assertEqual(dated["provider"], "FutureLab Z")

            arena_stealth = json.loads((raw_dir / "arena" / "latest.json").read_text())["models"][0]
            self.assertEqual(arena_stealth["organization"], "Stealth Lab")
            self.assertNotIn("release_date", arena_stealth)

    def test_vals_merge_recalibrates_lkg_on_systematic_index_shift(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            raw_dir = Path(tmpdir)
            vals_dir = raw_dir / "vals"
            vals_dir.mkdir(parents=True, exist_ok=True)

            # Seed 12 live-tracked models + 2 LKG-only models (1 sibling + 1 unrelated)
            existing_models = [
                {
                    "vals_model_name": "Grok 4.7 (xHigh)",
                    "provider": "xAI",
                    "vals_index": 58.62,
                    "finance_agent": 56.28,
                    "legal_bench": 45.72,
                    "tax_agent": 34.0,
                    "vibe_code": 75.03,
                    "cost_per_test_usd": 11.63,
                },
                {
                    "vals_model_name": "Grok 4.7 (High)",
                    "provider": "xAI",
                    "vals_index": 58.10,
                    "finance_agent": 60.10,
                    "legal_bench": 46.60,
                    "tax_agent": 33.80,
                    "vibe_code": 85.60,
                    "cost_per_test_usd": 9.55,
                },
                {
                    "vals_model_name": "Unrelated LKG Model",
                    "provider": "OpenAI",
                    "vals_index": 60.00,
                    "finance_agent": 55.00,
                    "legal_bench": 42.00,
                    "tax_agent": 30.00,
                    "vibe_code": 80.00,
                    "cost_per_test_usd": 5.00,
                },
            ]
            for i in range(1, 12):
                existing_models.append({
                    "vals_model_name": f"Anchor Model {i}",
                    "provider": "Anthropic",
                    "vals_index": 60.0 + i,
                    "finance_agent": 60.0,
                    "legal_bench": 50.0,
                    "tax_agent": 40.0,
                    "vibe_code": 90.0,
                    "cost_per_test_usd": 10.0,
                })

            (vals_dir / "latest.json").write_text(
                json.dumps({"fetched_at": "2026-11-23T00:00:00Z", "models": existing_models}),
                encoding="utf-8",
            )

            # Simulate a systematic Vals Index + Vibe Code recalibration (all 12 live models drop ~3% / ~12%)
            # while finance_agent, legal_bench, tax_agent remain unchanged on anchors.
            live_models = [
                {
                    "vals_model_name": "Grok 4.7",
                    "provider": "Unknown",
                    "vals_index": 56.53,
                    "finance_agent": 54.27,
                    "legal_bench": 44.09,
                    "tax_agent": 32.79,
                    "vibe_code": 72.36,
                    "cost_per_test_usd": 11.63,
                },
            ]
            for i in range(1, 12):
                live_models.append({
                    "vals_model_name": f"Anchor Model {i}",
                    "provider": "Anthropic",
                    "vals_index": round((60.0 + i) * 0.97, 2),
                    "finance_agent": 60.0,
                    "legal_bench": 50.0,
                    "tax_agent": 40.0,
                    "vibe_code": 79.2,
                    "cost_per_test_usd": 10.0,
                })

            fetcher = ValsFetcher(raw_dir=raw_dir, offline_mode=True)
            merged = fetcher.merge_with_lkg(live_models)
            by_name = {m["vals_model_name"]: m for m in merged}

            # Live model keeps its exact upstream score
            self.assertAlmostEqual(by_name["Grok 4.7 (xHigh)"]["vals_index"], 56.53, places=2)
            # LKG-only sibling is rescaled by the Grok 4.7 family ratio (56.53 / 58.62) and stays below xHigh
            expected_high = round(58.10 * (56.53 / 58.62), 2)
            self.assertAlmostEqual(by_name["Grok 4.7 (High)"]["vals_index"], expected_high, places=2)
            self.assertLess(by_name["Grok 4.7 (High)"]["vals_index"], by_name["Grok 4.7 (xHigh)"]["vals_index"])
            # Unchanged sub-metrics (finance/legal/tax) are NOT altered on LKG-only models
            self.assertEqual(by_name["Grok 4.7 (High)"]["finance_agent"], 60.10)
            self.assertEqual(by_name["Grok 4.7 (High)"]["legal_bench"], 46.60)
            self.assertEqual(by_name["Grok 4.7 (High)"]["tax_agent"], 33.80)
            # Systematically shifted vibe_code IS recalibrated
            self.assertLess(by_name["Grok 4.7 (High)"]["vibe_code"], 85.60)
            # Unrelated LKG-only model uses the global median ratio (~0.97)
            self.assertAlmostEqual(by_name["Unrelated LKG Model"]["vals_index"], round(60.00 * 0.97, 2), places=2)
            self.assertEqual(by_name["Unrelated LKG Model"]["finance_agent"], 55.00)

            # Save snapshot and verify a repeat merge with identical live scores is completely idempotent
            fetcher.save_snapshot(merged, status="live")
            merged_again = fetcher.merge_with_lkg(live_models)
            by_name_again = {m["vals_model_name"]: m for m in merged_again}
            self.assertEqual(by_name_again["Grok 4.7 (High)"]["vals_index"], expected_high)
            self.assertEqual(by_name_again["Unrelated LKG Model"]["vals_index"], round(60.00 * 0.97, 2))

    def test_aa_merge_keeps_ga_step_5_separate_from_step_5_preview(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            raw_dir = Path(tmpdir)
            aa_dir = raw_dir / "artificial_analysis"
            aa_dir.mkdir(parents=True, exist_ok=True)
            (aa_dir / "latest.json").write_text(json.dumps({
                "fetched_at": "2026-11-29T04:17:00Z",
                "models": [
                    {
                        "model_name": "Step 5 Preview",
                        "provider": "StepFun",
                        "release_date": "2026-10-08",
                        "license": "Apache-2.0",
                        "open_weights": True,
                        "context_window": 1000000,
                        "intelligence_index": 29.0,
                        "coding_index": 41.5,
                        "math_index": 48.0,
                        "aa_slug": "step-5-preview",
                    }
                ],
            }), encoding="utf-8")

            fetcher = ArtificialAnalysisFetcher(raw_dir=raw_dir, offline_mode=True)
            live_models = [
                {
                    "model_name": "Step 5",
                    "provider": "StepFun",
                    "context_window": 1000000,
                    "open_weights": False,
                    "intelligence_index": 40.0,
                    "coding_index": 44.8,
                    "math_index": 49.6,
                    "aa_slug": "step-5",
                    "_scraped_summary": True,
                }
            ]
            merged = fetcher.merge_with_lkg(live_models)
            by_name = {m["model_name"]: m for m in merged}
            self.assertIn("Step 5", by_name)
            self.assertIn("Step 5 Preview", by_name)
            self.assertEqual(by_name["Step 5"]["intelligence_index"], 40.0)
            self.assertEqual(by_name["Step 5"]["aa_slug"], "step-5")
            self.assertEqual(by_name["Step 5 Preview"]["intelligence_index"], 29.0)
            self.assertEqual(by_name["Step 5 Preview"]["aa_slug"], "step-5-preview")

    def test_vals_merge_keeps_deepseek_1214_and_1017_separate(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            raw_dir = Path(tmpdir)
            vals_dir = raw_dir / "vals"
            vals_dir.mkdir(parents=True, exist_ok=True)
            (vals_dir / "latest.json").write_text(json.dumps({
                "fetched_at": "2026-12-15T00:00:00Z",
                "models": [
                    {
                        "vals_model_name": "DeepSeek V4.1 Flash 1017 (Max)",
                        "provider": "DeepSeek",
                        "vals_index": 59.7,
                        "finance_agent": 57.31,
                        "legal_bench": 46.57,
                        "tax_agent": 34.63,
                        "vibe_code": 76.42,
                        "cost_per_test_usd": 0.66,
                    }
                ],
            }), encoding="utf-8")

            fetcher = ValsFetcher(raw_dir=raw_dir, offline_mode=True)
            live_models = [
                {
                    "vals_model_name": "DeepSeek V4.1 Flash 1214",
                    "provider": "DeepSeek",
                    "vals_index": 61.46,
                    "finance_agent": 65.2,
                    "legal_bench": 44.2,
                    "tax_agent": 41.8,
                    "vibe_code": 72.9,
                    "cost_per_test_usd": 0.87,
                },
                {
                    "vals_model_name": "DeepSeek V4.1 Flash 1017",
                    "provider": "DeepSeek",
                    "vals_index": 59.7,
                    "finance_agent": 57.31,
                    "legal_bench": 46.57,
                    "tax_agent": 34.63,
                    "vibe_code": 76.42,
                    "cost_per_test_usd": 0.66,
                },
            ]
            merged = fetcher.merge_with_lkg(live_models)
            by_name = {m["vals_model_name"]: m for m in merged}
            self.assertIn("DeepSeek V4.1 Flash 1214", by_name)
            self.assertIn("DeepSeek V4.1 Flash 1017 (Max)", by_name)
            self.assertEqual(by_name["DeepSeek V4.1 Flash 1214"]["vals_index"], 61.46)
            self.assertEqual(by_name["DeepSeek V4.1 Flash 1017 (Max)"]["vals_index"], 59.7)

    def test_arena_prefers_hf_dataset_before_archive_api(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            adapter = ArenaFetcher(raw_dir=Path(tmpdir), offline_mode=False)
            sample = [{"arena_model_id": "test-model", "text_elo": 1500}]
            with patch.object(adapter, "_fetch_from_hf_dataset", return_value=sample) as hf_mock, \
                 patch.object(adapter, "_fetch_from_archive_api") as api_mock, \
                 patch.object(adapter, "_fetch_from_github_archive") as gh_mock:
                result = adapter.fetch_live_models()
            self.assertEqual(result, sample)
            hf_mock.assert_called_once()
            api_mock.assert_not_called()
            gh_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
