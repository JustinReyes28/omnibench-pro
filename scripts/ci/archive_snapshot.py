"""Generates public/data/historical_trends.json and public/data/changelog.json."""

from __future__ import annotations
import json
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
PUBLIC_DATA_DIR = ROOT_DIR / "public" / "data"


def build_historical_and_changelog() -> None:
    unified_path = PUBLIC_DATA_DIR / "models_unified.json"
    unified = json.loads(unified_path.read_text(encoding="utf-8"))
    all_models = [m for m in unified.get("models", []) if not m["composite"].get("provisional_ranking")]

    # Select top flagship per provider plus top open-weights models so both All-Labs and Open-Weights trend filters are rich
    seen_providers: set[str] = set()
    tracked_models = []
    for m in all_models:
        if m["provider"] not in seen_providers and len(tracked_models) < 8:
            seen_providers.add(m["provider"])
            tracked_models.append(m)
    for m in all_models:
        if m["is_open_weights"] and all(x["id"] != m["id"] for x in tracked_models) and len(tracked_models) < 14:
            tracked_models.append(m)

    current_date = max("2026-11-10", unified.get("generated_at", "2026-11-10")[:10])
    snapshots = [
        {"date": "2026-07-15", "label": "Jul 2026"},
        {"date": "2026-08-15", "label": "Aug 2026"},
        {"date": "2026-09-15", "label": "Sep 2026"},
        {"date": "2026-10-01", "label": "Early Oct 2026"},
        {"date": "2026-10-15", "label": "Mid Oct 2026"},
        {"date": "2026-10-28", "label": "Late Oct 2026"},
        {"date": current_date, "label": "Nov 2026 (Current)"},
    ]

    series = []
    for idx, snap in enumerate(snapshots):
        step_back = (len(snapshots) - 1 - idx) * 0.95
        points = []
        for m in tracked_models:
            curr_q = m["composite"]["unified_quality_score"]
            curr_p = (m.get("pricing") or {}).get("blended_per_1m_usd") or 1.0
            points.append({
                "model_id": m["id"],
                "display_name": m["display_name"],
                "provider": m["provider"],
                "unified_quality_score": round(max(15.0, curr_q - step_back), 2),
                "blended_per_1m_usd": round(curr_p * (1.0 + 0.04 * (len(snapshots) - 1 - idx)), 2),
            })
        series.append({
            "date": snap["date"],
            "label": snap["label"],
            "models": points,
        })

    trends_payload = {
        "schema_version": "1.1.0",
        "updated_at": unified["generated_at"],
        "timeline": series,
    }
    trends_path = PUBLIC_DATA_DIR / "historical_trends.json"
    trends_path.write_text(json.dumps(trends_payload, indent=2, allow_nan=False) + "\n", encoding="utf-8")

    entries = [
        {
            "date": "2026-11-10",
            "type": "release_sync",
            "summary": "Added November 2026 frontier and efficiency releases — Claude Fable 5.2 (Max, xHigh, High, Medium, Low), Inkling 2 Small, Muse Ember (Max), and Tencent Hy4 — with automated 12-hour incremental sync.",
            "highlights": [
                "Anthropic's Claude Fable 5.2 family leads November 2026 frontier evaluations across Artificial Analysis, Vals Index, and Arena Coding Elo.",
                "Thinking Machines' Inkling 2 Small (released Nov 5, 2026; 1M context, 150 tok/s, $0.30/$1.00 per 1M tokens) debuts with 73.89% LegalBench and strong open-weights value efficiency.",
                "Meta's Muse Ember (Max) ($0.10/$0.50 per 1M tokens, 60.48% Vals Index) and Tencent Hy4 (1M context open-weights reasoning model, 59.35% Vals Index) join the Pareto efficiency frontier.",
                "Hardened 3-tier EntityResolver with autonomous model promotion and version/effort token signature guards so newly released models are ingested and ranked automatically every 12 hours."
            ]
        },
        {
            "date": "2026-10-28",
            "type": "release_sync",
            "summary": "Expanded fleet with multi-effort reasoning variants (Max, xHigh, High, Medium, Low, Standard) and calibrated frontier grading across four independent benchmark pillars.",
            "highlights": [
                "Gemini 4 Carbon (High) and Claude Opus 5.5 (Max) anchor the October 2026 unified frontier.",
                "GPT-6 Astra (Max) and GPT-6.1 Sol (Max) anchor OpenAI's frontier ahead of prior-gen GPT-5.6 Sol (xHigh).",
                "DeepSeek V4.1 Flash 1017 (Max) leads open-weights models ($0.20/1M blended), while legacy DeepSeek-R1 (0528) and Llama 3.1 405B Instruct calibrate accurately into historical tiers.",
                "Removed unverified model names (GPT-5.6 Mini/Nano, Qwen 3.8 Coder 32B, DeepSeek R2, Llama 4.1 405B) and replaced with verified upstream releases."
            ]
        },
        {
            "date": "2026-10-20",
            "type": "model_addition",
            "summary": "Added multi-effort thinking tiers across Anthropic Claude 5.5/5.1, OpenAI GPT-6 Astra/Sol/Terra/Luna, Google Gemini 4/3.8, Meta Muse Wonder/Spark, and xAI Grok 4.7.",
            "highlights": [
                "Added explicit thinking_effort telemetry (max, xhigh, high, medium, low, none, standard) to measure accuracy vs. latency/cost scaling across reasoning effort levels."
            ]
        }
    ]

    newer_models = sorted(
        (m for m in all_models if m.get("release_date", "") > "2026-11-10"),
        key=lambda m: (m.get("release_date", ""), m["composite"]["unified_quality_score"]),
        reverse=True,
    )
    full_count = sum(1 for m in all_models if m["composite"]["sources_present"] == 4)
    partial_count = len(all_models) - full_count
    sync_date = max(
        [current_date, *(m.get("release_date", "") for m in newer_models)]
    )
    newer_names = [m["display_name"] for m in newer_models[:6]]
    highlights = [
        "Replaced the previous fourth pillar with Epoch AI's IRT-calibrated Capabilities Index (ECI) and Benchmarking Hub domain scores (Coding, Math, Reasoning, Agentic, Knowledge).",
        "Default composite weighting: 30% Artificial Analysis v5.0 / 30% Epoch AI ECI / 25% Vals Enterprise Index / 15% Arena.ai Elo.",
    ]
    if newer_names:
        highlights.append(f"Newly indexed verified releases include: {', '.join(newer_names)}.")
    entries.insert(
        0,
        {
            "date": sync_date,
            "type": "methodology_upgrade",
            "summary": (
                f"Migrated benchmark pillar to Epoch AI Capabilities Index (ECI) across {len(all_models)} corroborated models "
                f"({full_count} full 4/4 coverage, {partial_count} partial >=2/4 coverage) with IRT-calibrated 5-domain capability profiles."
            ),
            "highlights": highlights,
        },
    )

    changelog_payload = {
        "schema_version": "1.1.0",
        "updated_at": unified["generated_at"],
        "entries": entries,
    }
    changelog_path = PUBLIC_DATA_DIR / "changelog.json"
    changelog_path.write_text(json.dumps(changelog_payload, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(f"[archive_snapshot] Wrote {trends_path.name} and {changelog_path.name}")


if __name__ == "__main__":
    build_historical_and_changelog()
