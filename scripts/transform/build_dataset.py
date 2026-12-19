"""Executes Phase 2 Entity Resolution & Normalization to build public/data/models_unified.json."""

from __future__ import annotations
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.transform.entity_resolver import (
    EntityResolver,
    _extract_explicit_date,
    _is_preview_text,
    is_stealth_model,
    model_family_key,
    release_family_key,
)
from scripts.transform.normalizer import (
    compute_capability_score,
    compute_percentile_ranks,
    compute_weighted_composite,
    mark_pareto_frontier,
)
from scripts.transform.schema import validate_canonical_model_record

ROOT_DIR = Path(__file__).resolve().parents[2]
RAW_DIR = ROOT_DIR / "data" / "raw"
PUBLIC_DATA_DIR = ROOT_DIR / "public" / "data"

_ALL_SOURCES = ("artificial_analysis", "epoch", "arena", "vals")
_FLAGSHIP_EFFORT_ORDER = {"max": 0, "xhigh": 1, "high": 2}
_EFFORT_PROXIMITY_SCALE = {
    "max": 0,
    "xhigh": 1,
    "high": 2,
    "medium": 3,
    "low": 4,
    "minimal": 5,
    "standard": 6,
    "none": 7,
}


def build_unified_dataset(
    aliases_path: Path | None = None,
    raw_dir: Path | None = None,
    public_data_dir: Path | None = None,
    unmatched_path: Path | None = None,
    min_sources: int = 2,
) -> dict[str, Any]:
    resolver = EntityResolver(aliases_path=aliases_path)
    src_root = raw_dir or RAW_DIR
    out_dir = public_data_dir or PUBLIC_DATA_DIR

    aa_raw = json.loads((src_root / "artificial_analysis" / "latest.json").read_text(encoding="utf-8"))
    ep_raw = json.loads((src_root / "epoch" / "latest.json").read_text(encoding="utf-8"))
    ar_raw = json.loads((src_root / "arena" / "latest.json").read_text(encoding="utf-8"))
    va_raw = json.loads((src_root / "vals" / "latest.json").read_text(encoding="utf-8"))

    aa_fetched_date = str(aa_raw.get("fetched_at") or "")[:10] or None
    ep_fetched_date = str(ep_raw.get("fetched_at") or "")[:10] or None
    ar_fetched_date = str(ar_raw.get("fetched_at") or "")[:10] or None
    va_fetched_date = str(va_raw.get("fetched_at") or "")[:10] or None

    def _item_default_date(item: dict[str, Any], fetched_date: str | None) -> str | None:
        return (
            str(item.get("release_date") or "")[:10]
            or str(item.get("first_seen") or "")[:10]
            or fetched_date
        )

    merged: dict[str, dict[str, Any]] = {}
    source_family_counts: dict[tuple[str, str, str], int] = {}

    def record_source_family(source_key: str, cid: str, meta: dict[str, Any]) -> None:
        fk = (source_key, meta["provider"], model_family_key(cid, meta["provider"]))
        source_family_counts[fk] = source_family_counts.get(fk, 0) + 1

    def ensure_record(cid: str, meta: dict[str, Any]) -> dict[str, Any]:
        if cid not in merged:
            merged[cid] = {
                "id": cid,
                "display_name": meta["display_name"],
                "provider": meta["provider"],
                "release_date": meta["release_date"],
                "license": meta["license"],
                "is_open_weights": bool(meta["is_open_weights"]),
                "context_window": int(meta["context_window"]),
                "reasoning_mode": meta["reasoning_mode"],
                "thinking_effort": meta.get("thinking_effort", "standard"),
                "pricing": {
                    "input_per_1m_usd": None,
                    "output_per_1m_usd": None,
                    "blended_per_1m_usd": None,
                },
                "performance": {
                    "output_tokens_per_sec": None,
                    "ttft_seconds": None,
                },
                "benchmarks": {
                    "artificial_analysis": None,
                    "epoch": None,
                    "arena": None,
                    "vals": None,
                },
            }
        return merged[cid]

    def sync_auto_metadata(
        cid: str,
        tier: str,
        meta: dict[str, Any],
        rec: dict[str, Any],
        item: dict[str, Any],
    ) -> None:
        if tier not in ("tier2_auto_promoted", "tier3_quarantine") and not meta.get("auto_promoted"):
            return
        item_rd = str(item.get("release_date") or "")[:10] or None
        item_lic = str(item.get("license") or "").strip() or None
        item_ow = item.get("open_weights") if "open_weights" in item else None
        if item_ow is None and item_lic:
            item_ow = item_lic.lower() not in ("proprietary", "commercial")
        item_ctx = int(item["context_window"]) if item.get("context_window") else None
        item_disp = str(item.get("display_name") or "").strip() or None
        updated_meta = resolver.apply_metadata_update(
            cid,
            release_date=item_rd,
            open_weights=item_ow,
            license_name=item_lic,
            context_window=item_ctx,
            display_name=item_disp,
            metadata_verified=bool(item.get("metadata_verified") or item_rd),
        )
        target_meta = updated_meta or meta
        if target_meta.get("provider") and target_meta["provider"] != "Unknown":
            rec["provider"] = target_meta["provider"]
        rec["release_date"] = target_meta["release_date"]
        rec["license"] = target_meta["license"]
        rec["is_open_weights"] = bool(target_meta["is_open_weights"])
        rec["context_window"] = int(target_meta["context_window"])
        rec["display_name"] = target_meta["display_name"]

    # 1. Artificial Analysis
    for item in aa_raw.get("models", []):
        cid, tier, meta = resolver.resolve(
            "artificial_analysis",
            item["model_name"],
            item.get("provider", "Unknown"),
            auto_promote=True,
            default_release_date=_item_default_date(item, aa_fetched_date),
        )
        if tier == "tier3_quarantine" or cid.startswith("unmatched-"):
            continue
        record_source_family("artificial_analysis", cid, meta)
        rec = ensure_record(cid, meta)
        sync_auto_metadata(cid, tier, meta, rec, item)
        rec["pricing"] = {
            "input_per_1m_usd": round(float(item["input_price_per_1m"]), 3) if item.get("input_price_per_1m") is not None else None,
            "output_per_1m_usd": round(float(item["output_price_per_1m"]), 3) if item.get("output_price_per_1m") is not None else None,
            "blended_per_1m_usd": round(float(item["blended_price_per_1m"]), 3) if item.get("blended_price_per_1m") is not None else None,
        }
        rec["performance"] = {
            "output_tokens_per_sec": round(float(item["output_tokens_per_second"]), 1) if item.get("output_tokens_per_second") is not None else None,
            "ttft_seconds": round(float(item["ttft_seconds"]), 2) if item.get("ttft_seconds") is not None else None,
        }
        rec["benchmarks"]["artificial_analysis"] = {
            "intelligence_index": round(float(item["intelligence_index"]), 2),
            "coding_index": round(float(item["coding_index"]), 2),
            "math_index": round(float(item["math_index"]), 2),
        }

    # 2. Epoch AI (ECI & Benchmarking Hub)
    epoch_match_rank: dict[str, tuple[int, int, int, str]] = {}
    for item in ep_raw.get("models", []):
        raw_ep_name = item.get("epoch_model_name") or item["display_name"]
        cid, tier, meta = resolver.resolve(
            "epoch",
            raw_ep_name,
            item.get("provider", "Unknown"),
            auto_promote=True,
            default_release_date=_item_default_date(item, ep_fetched_date),
        )
        if tier == "tier3_quarantine" or cid.startswith("unmatched-"):
            continue
        rank = (
            1 if tier == "tier1_exact" else 0,
            0 if _is_preview_text(raw_ep_name) else 1,
            int(item.get("benchmarks_evaluated") or 1),
            str(item.get("release_date") or ""),
        )
        if cid in epoch_match_rank and rank <= epoch_match_rank[cid]:
            continue
        epoch_match_rank[cid] = rank
        record_source_family("epoch", cid, meta)
        rec = ensure_record(cid, meta)
        sync_auto_metadata(cid, tier, meta, rec, item)

        def _opt_round(val: Any) -> float | None:
            return round(float(val), 2) if val is not None else None

        rec["benchmarks"]["epoch"] = {
            "eci": round(float(item["eci"]), 2),
            "eci_ci_low": round(float(item["eci_ci_low"]), 2),
            "eci_ci_high": round(float(item["eci_ci_high"]), 2),
            "coding_eci": _opt_round(item.get("coding_eci")),
            "math_eci": _opt_round(item.get("math_eci")),
            "reasoning_eci": _opt_round(item.get("reasoning_eci")),
            "agentic_eci": _opt_round(item.get("agentic_eci")),
            "knowledge_eci": _opt_round(item.get("knowledge_eci")),
            "benchmarks_evaluated": int(item.get("benchmarks_evaluated") or 1),
        }

    # 3. Arena.ai
    for item in ar_raw.get("models", []):
        cid, tier, meta = resolver.resolve(
            "arena",
            item.get("arena_model_id") or item["display_name"],
            item.get("organization", "Unknown"),
            auto_promote=True,
            default_release_date=_item_default_date(item, ar_fetched_date),
        )
        if tier == "tier3_quarantine" or cid.startswith("unmatched-"):
            continue
        record_source_family("arena", cid, meta)
        rec = ensure_record(cid, meta)
        sync_auto_metadata(cid, tier, meta, rec, item)
        rec["benchmarks"]["arena"] = {
            "text_elo": int(item["text_elo"]),
            "text_ci_lower": int(item["text_ci_lower"]),
            "text_ci_upper": int(item["text_ci_upper"]),
            "coding_elo": int(item["coding_elo"]),
            "vision_elo": int(item["vision_elo"]) if item.get("vision_elo") is not None else None,
            "votes": int(item["votes"]),
        }

    # 4. Vals.ai
    for item in va_raw.get("models", []):
        cid, tier, meta = resolver.resolve(
            "vals",
            item["vals_model_name"],
            item.get("provider", "Unknown"),
            auto_promote=True,
            default_release_date=_item_default_date(item, va_fetched_date),
        )
        if tier == "tier3_quarantine" or cid.startswith("unmatched-"):
            continue
        record_source_family("vals", cid, meta)
        rec = ensure_record(cid, meta)
        sync_auto_metadata(cid, tier, meta, rec, item)
        rec["benchmarks"]["vals"] = {
            "vals_index": round(float(item["vals_index"]), 2),
            "finance_agent": round(float(item["finance_agent"]), 2),
            "legal_bench": round(float(item["legal_bench"]), 2),
            "tax_agent": round(float(item["tax_agent"]), 2),
            "vibe_code": round(float(item["vibe_code"]), 2),
            "cost_per_test_usd": round(float(item["cost_per_test_usd"]), 2) if item.get("cost_per_test_usd") is not None else None,
        }

    def _is_auto_promoted(cid: str) -> bool:
        entry = resolver.canonical_models.get(cid)
        return bool((entry and entry.get("auto_promoted")) or cid in resolver.auto_promoted_ids)

    def _is_curated(cid: str) -> bool:
        entry = resolver.canonical_models.get(cid)
        return bool(entry and not entry.get("auto_promoted") and cid not in resolver.auto_promoted_ids)

    # 5. Bidirectional Cross-Source Flagship Effort Coalescing:
    # When sources like Vals/Arena omit effort tiers (e.g. "Gemini 4 Hydrogen") while AA splits
    # explicit tiers (xhigh/high/medium/low), link the untagged temporary entry onto the flagship tier.
    by_family: dict[tuple[str, str], list[str]] = {}
    for cid, rec in merged.items():
        fk = (rec["provider"], model_family_key(cid, rec["provider"]))
        by_family.setdefault(fk, []).append(cid)

    for fk, cids in by_family.items():
        if len(cids) < 2:
            continue
        targets = sorted(
            (
                c
                for c in cids
                if merged[c].get("thinking_effort") in _FLAGSHIP_EFFORT_ORDER
                and (
                    _is_curated(c)
                    or merged[c]["benchmarks"].get("artificial_analysis") is not None
                )
            ),
            key=lambda c: (
                0 if merged[c]["benchmarks"].get("artificial_analysis") is not None else 1,
                _FLAGSHIP_EFFORT_ORDER[merged[c]["thinking_effort"]],
            ),
        )
        if not targets:
            continue

        for std_cid in cids:
            if std_cid not in merged:
                continue
            # Never retire or delete curated canonical entries during automatic coalescing
            if not _is_auto_promoted(std_cid):
                continue
            std_rec = merged[std_cid]
            if std_rec.get("thinking_effort", "standard") != "standard":
                continue
            if std_rec.get("reasoning_mode") == "non_reasoning" or "non-reasoning" in std_rec.get("display_name", "").lower():
                continue
            std_sources = {s for s in _ALL_SOURCES if std_rec["benchmarks"].get(s) is not None}
            if not std_sources:
                continue
            if not all(source_family_counts.get((s, fk[0], fk[1]), 0) == 1 for s in std_sources):
                continue

            for tgt_cid in targets:
                if tgt_cid == std_cid or tgt_cid not in merged:
                    continue
                tgt_rec = merged[tgt_cid]
                tgt_sources = {s for s in _ALL_SOURCES if tgt_rec["benchmarks"].get(s) is not None}
                if std_sources.isdisjoint(tgt_sources):
                    merged.pop(std_cid)
                    for s in _ALL_SOURCES:
                        if std_rec["benchmarks"].get(s) is not None and tgt_rec["benchmarks"].get(s) is None:
                            tgt_rec["benchmarks"][s] = std_rec["benchmarks"][s]
                    if tgt_rec["pricing"]["blended_per_1m_usd"] is None and std_rec["pricing"]["blended_per_1m_usd"] is not None:
                        tgt_rec["pricing"] = std_rec["pricing"]
                    if tgt_rec["performance"]["output_tokens_per_sec"] is None and std_rec["performance"]["output_tokens_per_sec"] is not None:
                        tgt_rec["performance"] = std_rec["performance"]
                    if std_rec["context_window"] > tgt_rec["context_window"]:
                        tgt_rec["context_window"] = std_rec["context_window"]
                    if not tgt_rec.get("is_open_weights") and std_rec.get("is_open_weights"):
                        tgt_rec["is_open_weights"] = True
                        tgt_rec["license"] = std_rec["license"]
                    resolver.merge_and_retire_canonical(std_cid, tgt_cid)
                    break

    # 5b. Order-independent sibling release-date & metadata backfill for unverified auto-promoted entries
    def _has_explicit_stamp(cid: str, rec: dict[str, Any]) -> bool:
        if _extract_explicit_date(rec["display_name"], default_date=rec["release_date"])[0] is not None:
            return True
        entry = resolver.canonical_models.get(cid, {})
        for alias_list in (entry.get("aliases") or {}).values():
            for alias in alias_list:
                if _extract_explicit_date(str(alias), default_date=rec["release_date"])[0] is not None:
                    return True
        return False

    exact_donor_dates: dict[tuple[str, str], list[str]] = {}
    release_donor_dates: dict[tuple[str, str], list[str]] = {}
    exact_donor_ow: dict[tuple[str, str], tuple[bool, str | None, int]] = {}

    for cid, rec in merged.items():
        meta = resolver.canonical_models.get(cid, {})
        prov = rec["provider"]
        mf_key = (prov, model_family_key(cid, prov))
        rf_key = (prov, release_family_key(cid, prov))
        is_verified = bool(meta.get("metadata_verified", not meta.get("auto_promoted", False)))
        if (is_verified or _has_explicit_stamp(cid, rec)) and rec.get("release_date"):
            if mf_key[1]:
                exact_donor_dates.setdefault(mf_key, []).append(str(rec["release_date"]))
            if rf_key[1]:
                release_donor_dates.setdefault(rf_key, []).append(str(rec["release_date"]))
        if mf_key[1] and (rec.get("is_open_weights") or rec.get("context_window", 128000) > 128000):
            cur_ow, cur_lic, cur_ctx = exact_donor_ow.get(mf_key, (False, None, 128000))
            cand_lic = str(rec.get("license") or "").strip()
            new_lic = (
                cand_lic
                if cand_lic and cand_lic.lower() not in ("proprietary", "commercial", "other")
                else cur_lic
            )
            exact_donor_ow[mf_key] = (
                cur_ow or bool(rec.get("is_open_weights")),
                new_lic,
                max(cur_ctx, int(rec.get("context_window") or 128000)),
            )

    for cid, rec in merged.items():
        if not _is_auto_promoted(cid):
            continue
        meta = resolver.canonical_models.get(cid, {})
        prov = rec["provider"]
        mf_key = (prov, model_family_key(cid, prov))
        rf_key = (prov, release_family_key(cid, prov))

        donor_rd: str | None = None
        if not meta.get("metadata_verified") and not _has_explicit_stamp(cid, rec):
            cands = exact_donor_dates.get(mf_key) or release_donor_dates.get(rf_key)
            if cands:
                donor_rd = min(cands)

        d_ow, d_lic, d_ctx = exact_donor_ow.get(mf_key, (False, None, 128000))
        apply_ow = True if d_ow and not rec.get("is_open_weights") else None
        apply_lic = d_lic if d_lic and rec.get("license") in (None, "", "Proprietary", "Commercial", "other") else None
        apply_ctx = d_ctx if d_ctx > int(rec.get("context_window") or 128000) else None

        if donor_rd and donor_rd != rec.get("release_date") or apply_ow or apply_lic or apply_ctx:
            updated_meta = resolver.apply_metadata_update(
                cid,
                release_date=donor_rd,
                open_weights=apply_ow,
                license_name=apply_lic,
                context_window=apply_ctx,
                metadata_verified=False,
            )
            if updated_meta:
                rec["release_date"] = updated_meta["release_date"]
                rec["is_open_weights"] = bool(updated_meta["is_open_weights"])
                rec["license"] = updated_meta["license"]
                rec["context_window"] = int(updated_meta["context_window"])

    # 6. Quarantine stealth/unattributable, empty-benchmark, or pre-2026 single-source Arena historical records
    def _should_quarantine(cid: str, rec: dict[str, Any]) -> bool:
        if is_stealth_model(rec["provider"], rec["display_name"]):
            return True
        present_sources = [k for k in _ALL_SOURCES if rec["benchmarks"].get(k) is not None]
        if len(present_sources) < 1:
            return True
        if (
            _is_auto_promoted(cid)
            and present_sources == ["arena"]
            and str(rec.get("release_date") or "") < "2026-01-01"
        ):
            return True
        return False

    invalid_cids = [
        cid
        for cid, rec in merged.items()
        if _should_quarantine(cid, rec)
    ]
    for cid in invalid_cids:
        is_auto = _is_auto_promoted(cid)
        rec = merged.pop(cid)
        present_sources = [k for k in _ALL_SOURCES if rec["benchmarks"].get(k) is not None]
        if is_auto:
            resolver.auto_promoted_ids.discard(cid)
            if resolver.canonical_models.pop(cid, None) is not None:
                resolver.registry_dirty = True
        resolver.unmatched_queue.append({
            "provisional_id": f"unmatched-{cid}",
            "source_keys": present_sources,
            "raw_name": rec["display_name"],
            "provider": rec["provider"],
            "sources_present": len(present_sources),
        })

    resolver.save_registry(path=aliases_path)
    resolver.save_unmatched_queue(path=unmatched_path)

    # Snapshot direct Arena donors per family BEFORE the >= min_sources gate pops single-source Arena siblings
    # (e.g., Arena publishes "Gemini 4 Neon (High)" while AA/Epoch AI/Vals corroborate "Gemini 4 Neon (xHigh)").
    arena_donors_by_family: dict[tuple[str, str], list[tuple[str, str, dict[str, Any]]]] = {}
    for cid, rec in merged.items():
        ar_block = rec["benchmarks"].get("arena")
        if ar_block is None:
            continue
        if rec.get("reasoning_mode") == "non_reasoning" or "non-reasoning" in rec.get("display_name", "").lower():
            continue
        fk = (rec["provider"], model_family_key(cid, rec["provider"]))
        if fk[1]:
            arena_donors_by_family.setdefault(fk, []).append(
                (cid, str(rec.get("thinking_effort") or "standard"), dict(ar_block))
            )

    # 6b. Gate published leaderboard to corroborated multi-source models (>= min_sources) BEFORE normalization,
    # while keeping valid single-source models tracked in model_aliases.json so they auto-graduate smoothly once
    # a 2nd independent benchmark evaluates them.
    gated_out_cids = [
        cid
        for cid, rec in merged.items()
        if sum(1 for k in _ALL_SOURCES if rec["benchmarks"].get(k) is not None) < max(1, min_sources)
    ]
    for cid in gated_out_cids:
        merged.pop(cid, None)

    # 6c. Transparent Sibling Effort-Tier Arena Fallback:
    # For corroborated reasoning models missing a direct Arena ELO (e.g. xhigh when Arena only tracks high),
    # inherit the closest sibling effort tier's Arena ELO with explicit provenance (`inherited_from_effort`)
    # without merging or altering canonical identities in model_aliases.json.
    for cid, rec in merged.items():
        if rec["benchmarks"].get("arena") is not None:
            continue
        if rec.get("reasoning_mode") == "non_reasoning" or "non-reasoning" in rec.get("display_name", "").lower():
            continue
        fk = (rec["provider"], model_family_key(cid, rec["provider"]))
        donors = arena_donors_by_family.get(fk)
        if not donors:
            continue
        target_effort = str(rec.get("thinking_effort") or "standard")
        target_pos = _EFFORT_PROXIMITY_SCALE.get(target_effort, 6)
        candidates = [d for d in donors if d[0] != cid]
        if not candidates:
            continue
        candidates.sort(
            key=lambda d: (
                abs(_EFFORT_PROXIMITY_SCALE.get(d[1], 6) - target_pos),
                _EFFORT_PROXIMITY_SCALE.get(d[1], 6),
                -int(d[2].get("votes") or 0),
                -int(d[2].get("text_elo") or 0),
            )
        )
        _, donor_effort, donor_arena = candidates[0]
        inherited = dict(donor_arena)
        inherited["inherited_from_effort"] = donor_effort
        rec["benchmarks"]["arena"] = inherited

    # Compute calibrated normalized scores across all 4 sources
    aa_map = {
        cid: r["benchmarks"]["artificial_analysis"]["intelligence_index"]
        for cid, r in merged.items()
        if r["benchmarks"]["artificial_analysis"]
    }
    ep_map = {
        cid: r["benchmarks"]["epoch"]["eci"]
        for cid, r in merged.items()
        if r["benchmarks"]["epoch"]
    }
    ar_map = {
        cid: (
            0.55 * float(r["benchmarks"]["arena"]["text_elo"])
            + 0.45 * float(r["benchmarks"]["arena"]["coding_elo"])
        )
        for cid, r in merged.items()
        if r["benchmarks"]["arena"]
    }
    va_map = {
        cid: r["benchmarks"]["vals"]["vals_index"]
        for cid, r in merged.items()
        if r["benchmarks"]["vals"]
    }

    aa_norm = compute_percentile_ranks(aa_map)
    ep_norm = compute_percentile_ranks(ep_map)
    ar_norm = compute_percentile_ranks(ar_map)
    va_norm = compute_percentile_ranks(va_map)

    aa_code_norm = compute_percentile_ranks({cid: r["benchmarks"]["artificial_analysis"]["coding_index"] for cid, r in merged.items() if r["benchmarks"]["artificial_analysis"]})
    aa_math_norm = compute_percentile_ranks({cid: r["benchmarks"]["artificial_analysis"]["math_index"] for cid, r in merged.items() if r["benchmarks"]["artificial_analysis"]})
    ep_code_norm = compute_percentile_ranks({cid: r["benchmarks"]["epoch"]["coding_eci"] for cid, r in merged.items() if r["benchmarks"]["epoch"] and r["benchmarks"]["epoch"].get("coding_eci") is not None})
    ep_math_norm = compute_percentile_ranks({cid: r["benchmarks"]["epoch"]["math_eci"] for cid, r in merged.items() if r["benchmarks"]["epoch"] and r["benchmarks"]["epoch"].get("math_eci") is not None})
    ep_reas_norm = compute_percentile_ranks({cid: r["benchmarks"]["epoch"]["reasoning_eci"] for cid, r in merged.items() if r["benchmarks"]["epoch"] and r["benchmarks"]["epoch"].get("reasoning_eci") is not None})
    ep_agent_norm = compute_percentile_ranks({cid: r["benchmarks"]["epoch"]["agentic_eci"] for cid, r in merged.items() if r["benchmarks"]["epoch"] and r["benchmarks"]["epoch"].get("agentic_eci") is not None})
    ep_know_norm = compute_percentile_ranks({cid: r["benchmarks"]["epoch"]["knowledge_eci"] for cid, r in merged.items() if r["benchmarks"]["epoch"] and r["benchmarks"]["epoch"].get("knowledge_eci") is not None})
    ar_text_norm = compute_percentile_ranks({cid: float(r["benchmarks"]["arena"]["text_elo"]) for cid, r in merged.items() if r["benchmarks"]["arena"]})
    ar_code_norm = compute_percentile_ranks({cid: float(r["benchmarks"]["arena"]["coding_elo"]) for cid, r in merged.items() if r["benchmarks"]["arena"]})
    va_fin_norm = compute_percentile_ranks({cid: r["benchmarks"]["vals"]["finance_agent"] for cid, r in merged.items() if r["benchmarks"]["vals"]})
    va_leg_norm = compute_percentile_ranks({cid: r["benchmarks"]["vals"]["legal_bench"] for cid, r in merged.items() if r["benchmarks"]["vals"]})
    va_tax_norm = compute_percentile_ranks({cid: r["benchmarks"]["vals"]["tax_agent"] for cid, r in merged.items() if r["benchmarks"]["vals"]})
    va_vibe_norm = compute_percentile_ranks({cid: r["benchmarks"]["vals"]["vibe_code"] for cid, r in merged.items() if r["benchmarks"]["vals"]})

    models_list: list[dict[str, Any]] = []
    for cid, rec in merged.items():
        b = rec["benchmarks"]
        sources_present = sum(1 for k in ("artificial_analysis", "epoch", "arena", "vals") if b.get(k) is not None)
        coverage_ratio = round(sources_present / 4.0, 2)

        pillars = {
            "aa": aa_norm.get(cid),
            "ep": ep_norm.get(cid),
            "ar": ar_norm.get(cid),
            "va": va_norm.get(cid),
        }
        unified_q = compute_weighted_composite(pillars, {"aa": 30.0, "ep": 30.0, "ar": 15.0, "va": 25.0})

        cap_coding = compute_capability_score(
            {
                "aa_code": aa_code_norm.get(cid),
                "ep_code": ep_code_norm.get(cid),
                "ar_code": ar_code_norm.get(cid),
                "va_vibe": va_vibe_norm.get(cid),
            },
            {"aa_code": 40.0, "ep_code": 25.0, "ar_code": 20.0, "va_vibe": 15.0},
        )
        cap_reasoning = compute_capability_score(
            {
                "aa_intel": aa_norm.get(cid),
                "aa_math": aa_math_norm.get(cid),
                "ep_eci": ep_norm.get(cid),
                "ep_reas": ep_reas_norm.get(cid),
                "ep_math": ep_math_norm.get(cid),
            },
            {"aa_intel": 20.0, "aa_math": 20.0, "ep_eci": 20.0, "ep_reas": 20.0, "ep_math": 20.0},
        )
        cap_agentic = compute_capability_score(
            {
                "ep_agent": ep_agent_norm.get(cid),
                "va_fin": va_fin_norm.get(cid),
                "va_tax": va_tax_norm.get(cid),
            },
            {"ep_agent": 40.0, "va_fin": 35.0, "va_tax": 25.0},
        )
        cap_enterprise = compute_capability_score(
            {
                "va_idx": va_norm.get(cid),
                "va_fin": va_fin_norm.get(cid),
                "va_leg": va_leg_norm.get(cid),
                "va_tax": va_tax_norm.get(cid),
                "ep_know": ep_know_norm.get(cid),
            },
            {"va_idx": 35.0, "va_fin": 20.0, "va_leg": 20.0, "va_tax": 15.0, "ep_know": 10.0},
        )
        cap_chat = compute_capability_score(
            {
                "ar_text": ar_text_norm.get(cid),
                "ep_know": ep_know_norm.get(cid),
            },
            {"ar_text": 65.0, "ep_know": 35.0},
        )

        # Ensure every active model retains at least one finite capability dimension even on minimal synthetic fixtures
        if not any(v is not None for v in (cap_coding, cap_reasoning, cap_agentic, cap_enterprise, cap_chat)):
            if ar_text_norm.get(cid) is not None:
                cap_chat = round(ar_text_norm[cid], 1)
            elif aa_norm.get(cid) is not None:
                cap_reasoning = round(aa_norm[cid], 1)
            elif ep_norm.get(cid) is not None:
                cap_reasoning = round(ep_norm[cid], 1)
            elif va_norm.get(cid) is not None:
                cap_enterprise = round(va_norm[cid], 1)

        code_pillars = {
            "aa": aa_code_norm.get(cid),
            "ep": ep_code_norm.get(cid),
            "ar": ar_code_norm.get(cid),
            "va": va_vibe_norm.get(cid),
        }
        coding_comp = (
            cap_coding
            if cap_coding is not None
            else compute_weighted_composite(code_pillars, {"aa": 40.0, "ep": 25.0, "ar": 20.0, "va": 15.0})
        )

        ent_pillars = {
            "aa": aa_norm.get(cid),
            "ep": ep_norm.get(cid),
            "ar": ar_norm.get(cid),
            "va": va_norm.get(cid),
        }
        enterprise_comp = (
            cap_enterprise
            if cap_enterprise is not None
            else compute_weighted_composite(ent_pillars, {"aa": 25.0, "ep": 20.0, "ar": 5.0, "va": 50.0})
        )

        blended_price = rec["pricing"]["blended_per_1m_usd"]
        if blended_price is not None and blended_price > 0:
            raw_eff = unified_q / (1.0 + math.log10(max(0.05, blended_price) * 12.0))
            value_eff = round(max(10.0, min(99.5, raw_eff * 1.40)), 2)
        else:
            value_eff = round(unified_q * 0.75, 2)

        rec["normalized_pillars"] = {
            "aa": pillars["aa"],
            "ep": pillars["ep"],
            "ar": pillars["ar"],
            "va": pillars["va"],
        }
        rec["capabilities"] = {
            "coding": cap_coding,
            "reasoning": cap_reasoning,
            "agentic": cap_agentic,
            "enterprise": cap_enterprise,
            "chat": cap_chat,
        }
        rec["composite"] = {
            "sources_present": sources_present,
            "coverage_ratio": coverage_ratio,
            "provisional_ranking": cid.startswith("unmatched-"),
            "unified_quality_score": unified_q,
            "coding_composite_score": coding_comp,
            "enterprise_agent_score": enterprise_comp,
            "value_efficiency_score": value_eff,
            "is_pareto_optimal": False,
        }
        models_list.append(rec)

    mark_pareto_frontier(models_list)

    models_list.sort(
        key=lambda x: (
            not x["composite"]["provisional_ranking"],
            x["composite"]["unified_quality_score"],
        ),
        reverse=True,
    )

    for m in models_list:
        validate_canonical_model_record(m)

    payload = {
        "schema_version": "1.2.0",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sources_metadata": {
            "artificial_analysis": {
                "last_updated": aa_raw.get("fetched_at", "2026-10-28T06:00:00Z"),
                "status": aa_raw.get("fetch_status", "live"),
                "url": "https://artificialanalysis.ai/",
                "methodology_url": "https://artificialanalysis.ai/methodology/intelligence-benchmarking",
            },
            "epoch": {
                "last_updated": ep_raw.get("fetched_at", "2026-12-19T00:00:00Z"),
                "release": ep_raw.get("release", "2026-12-19"),
                "status": ep_raw.get("fetch_status", "live"),
                "url": "https://epoch.ai/eci",
                "methodology_url": "https://epoch.ai/benchmarks/about",
            },
            "arena": {
                "last_updated": ar_raw.get("fetched_at", "2026-10-28T06:00:00Z"),
                "status": ar_raw.get("fetch_status", "live"),
                "url": "https://arena.ai/leaderboard",
                "hf_url": "https://huggingface.co/spaces/lmarena-ai/arena-leaderboard",
            },
            "vals": {
                "last_updated": va_raw.get("fetched_at", "2026-10-28T06:00:00Z"),
                "status": va_raw.get("fetch_status", "live"),
                "url": "https://www.vals.ai/benchmarks",
                "methodology_url": "https://www.vals.ai/methodology",
            },
        },
        "models": models_list,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "models_unified.json"
    serialized = json.dumps(payload, indent=2, allow_nan=False)
    if len(serialized.encode("utf-8")) > 450 * 1024:
        serialized = json.dumps(payload, separators=(",", ":"), allow_nan=False)
    out_path.write_text(serialized + "\n", encoding="utf-8")
    size_kb = out_path.stat().st_size / 1024.0
    print(
        f"[build_dataset] Built {len(models_list)} canonical models ({size_kb:.1f} KB) | "
        f"Pareto optimal={sum(1 for m in models_list if m['composite']['is_pareto_optimal'])} | "
        f"Gated <{min_sources}src={len(gated_out_cids)} | "
        f"Unmatched quarantined={len(resolver.unmatched_queue)}"
    )
    return payload


if __name__ == "__main__":
    build_unified_dataset()
