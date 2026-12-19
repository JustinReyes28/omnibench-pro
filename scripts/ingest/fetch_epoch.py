"""Epoch AI Capabilities Index (ECI) and Benchmarking Hub ingestion adapter."""

from __future__ import annotations

import csv
import io
import json
import math
import re
import zipfile
from collections import defaultdict
from typing import Any

from scripts.ingest.base_fetcher import BaseFetcher
from scripts.transform.entity_resolver import (
    EntityResolver,
    _infer_effort_and_mode,
    _infer_provider,
    model_family_key,
)

_EFFORT_SUFFIX_MAP: tuple[tuple[str, str], ...] = (
    ("_max", "Max"),
    ("_xhigh", "xHigh"),
    ("_high", "High"),
    ("_medium", "Medium"),
    ("_low", "Low"),
    ("_minimal", "Minimal"),
    ("_none", "Non-Reasoning"),
)
_EFFORT_RANK: dict[str, int] = {
    "Max": 0,
    "xHigh": 1,
    "High": 2,
    "Medium": 3,
    "Low": 4,
    "Minimal": 5,
    "Non-Reasoning": 6,
}
_EXCLUDED_VERSION_SUBSTRINGS = ("_unknown", "fallback", "promax", "pre-release", "-together", "-self-hosted")

_EPOCH_ORG_MAP: dict[str, str] = {
    "google deepmind": "Google",
    "meta ai": "Meta",
    "z.ai (zhipu ai)": "Z.AI",
    "zhipu ai": "Z.AI",
    "microsoft research": "Microsoft",
    "technology innovation institute": "TII",
}


def _norm_bench_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").lower())


CODING_BENCHMARKS = frozenset(
    _norm_bench_key(b)
    for b in (
        "MirrorCode",
        "FrontierSWE",
        "FrontierCode",
        "Aider polyglot",
        "Terminal Bench",
        "GSO-Bench",
        "WeirdML",
        "WeirdML v3",
        "PostTrainBench",
        "Surface Evolver Bench",
        "Cybench",
        "ExploitBench",
    )
)
MATH_BENCHMARKS = frozenset(
    _norm_bench_key(b)
    for b in (
        "FrontierMath-Tiers-1-3-v2-Private",
        "FrontierMath-Tier-4-v2-Private",
        "FrontierMath-2025-02-28-Private",
        "FrontierMath-Tier-4-2025-07-01-Private",
        "OTIS Mock AIME 2024-2025",
        "MATH level 5",
        "ProofBench",
        "GSM8K",
    )
)
REASONING_BENCHMARKS = frozenset(
    _norm_bench_key(b)
    for b in (
        "GPQA diamond",
        "ARC-AGI-2",
        "ARC-AGI",
        "SimpleBench",
        "CritPt v2",
        "DTBench",
        "BBH",
        "ARC AI2",
        "VPCT",
        "MazeBench",
        "Chess Puzzles",
        "Mystery Game Puzzles",
        "Furniture Assembly",
    )
)
AGENTIC_BENCHMARKS = frozenset(
    _norm_bench_key(b)
    for b in (
        "APEX-Agents",
        "Remote Labor Index",
        "GDPval",
        "OSWorld 2.0",
        "OSWorld",
        "The Agent Company",
        "METR Time Horizons",
        "EBR-bench",
        "SpireClimb",
        "Balrog",
        "DeepResearch Bench",
        "Furniture Assembly",
        "Terminal Bench",
        "FrontierSWE",
        "MirrorCode",
    )
)
KNOWLEDGE_BENCHMARKS = frozenset(
    _norm_bench_key(b)
    for b in (
        "SimpleQA Verified",
        "MMLU",
        "LMCA",
        "fictionlivebench",  # Epoch AI's Fiction.liveBench long-context eval (unrelated to LiveBench)
        "CL-bench",
        "CL-bench Life",
        "HellaSwag",
        "Winogrande",
        "PIQA",
        "LAMBADA",
        "TriviaQA",
        "OpenBookQA",
        "ANLI",
        "GeoBench",
    )
)


def _normalize_epoch_provider(raw_org: str, model_name: str) -> str:
    s = (raw_org or "").strip()
    if not s:
        return _infer_provider(model_name, "Unknown")
    mapped_full = _EPOCH_ORG_MAP.get(s.lower())
    if mapped_full:
        return _infer_provider(model_name, mapped_full)
    first = s.split(",", 1)[0].strip()
    mapped_first = _EPOCH_ORG_MAP.get(first.lower(), first)
    return _infer_provider(model_name, mapped_first)


def _extract_effort_label(model_version: str) -> str | None:
    lowered = (model_version or "").strip().lower()
    if not lowered or any(bad in lowered for bad in _EXCLUDED_VERSION_SUBSTRINGS):
        return None
    for suffix, label in _EFFORT_SUFFIX_MAP:
        if lowered.endswith(suffix):
            return label
    return None


def _safe_float(val: Any) -> float | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s.lower() in ("nan", "inf", "-inf", "null", "none", "n/a"):
        return None
    try:
        f = float(s)
    except ValueError:
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return f


def _read_csv_rows(csv_text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(csv_text)))


class EpochFetcher(BaseFetcher):
    source_key = "epoch"
    source_name = "Epoch AI"
    source_url = "https://epoch.ai/eci"
    model_id_field = "epoch_model_name"
    default_timeout = 45.0
    zip_url = "https://epoch.ai/data/benchmark_data.zip"
    eci_csv_url = "https://epoch.ai/data/eci_scores.csv"
    edi_csv_url = "https://epoch.ai/data/edi_scores.csv"
    processed_csv_url = "https://epoch.ai/data/processed_data_for_eci.csv"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._latest_release: str | None = None

    def get_extra_meta(self) -> dict[str, Any] | None:
        if self._latest_release:
            return {"release": self._latest_release}
        return None

    @staticmethod
    def fit_1d_irt(
        obs: list[tuple[float, float, float]],
        prior_eci: float = 140.0,
        sigma_prior: float = 12.0,
    ) -> float:
        """1D MAP logistic IRT estimator via 25-step Newton-Raphson."""
        c = float(prior_eci)
        inv_var = 1.0 / (sigma_prior * sigma_prior) if sigma_prior > 0 else 1e-4
        for _ in range(25):
            grad = -(c - prior_eci) * inv_var
            hess = -inv_var
            for p, d, a in obs:
                p_clamped = max(0.005, min(0.995, float(p)))
                z = max(-30.0, min(30.0, float(a) * (c - float(d))))
                sig = 1.0 / (1.0 + math.exp(-z))
                grad += float(a) * (p_clamped - sig)
                hess -= float(a) * float(a) * sig * (1.0 - sig)
            if abs(hess) < 1e-12:
                break
            step = grad / hess
            c -= max(-10.0, min(10.0, step))
            if abs(step) < 1e-5:
                break
        return round(max(20.0, min(250.0, c)), 2)

    @classmethod
    def _compute_domain_ecis(
        cls,
        bench_scores: dict[str, float],
        edi_map: dict[str, tuple[float, float]],
        prior_eci: float,
    ) -> dict[str, float | None]:
        def _fit_set(bench_set: frozenset[str]) -> float | None:
            obs = [
                (bench_scores[b], edi_map[b][0], edi_map[b][1])
                for b in bench_set
                if b in bench_scores and b in edi_map
            ]
            if not obs:
                return None
            return cls.fit_1d_irt(obs, prior_eci=prior_eci, sigma_prior=12.0)

        return {
            "coding_eci": _fit_set(CODING_BENCHMARKS),
            "math_eci": _fit_set(MATH_BENCHMARKS),
            "reasoning_eci": _fit_set(REASONING_BENCHMARKS),
            "agentic_eci": _fit_set(AGENTIC_BENCHMARKS),
            "knowledge_eci": _fit_set(KNOWLEDGE_BENCHMARKS),
        }

    def _parse_epoch_tables(
        self,
        eci_rows: list[dict[str, str]],
        edi_rows: list[dict[str, str]],
        processed_rows: list[dict[str, str]],
        benchmark_meta_rows: list[dict[str, str]] | None = None,
        model_meta_rows: list[dict[str, str]] | None = None,
        ver_scores: dict[str, dict[str, float]] | None = None,
    ) -> list[dict[str, Any]]:
        edi_map: dict[str, tuple[float, float]] = {}
        for row in edi_rows:
            bname = (row.get("benchmark_name") or row.get("benchmark") or "").strip()
            edi_val = _safe_float(row.get("edi"))
            slope_val = _safe_float(row.get("estimated_slope_scaled") or row.get("discriminability_scaled"))
            if bname and edi_val is not None and slope_val is not None and slope_val > 0:
                edi_map[_norm_bench_key(bname)] = (edi_val, slope_val)

        proc_by_model: dict[str, dict[str, float]] = defaultdict(dict)
        for row in processed_rows:
            model_name = (row.get("Model") or row.get("model") or "").strip()
            bname = (row.get("benchmark") or "").strip()
            perf = _safe_float(row.get("performance"))
            if not model_name or not bname or perf is None:
                continue
            bkey = _norm_bench_key(bname)
            p_clamped = max(0.0, min(1.0, perf))
            if bkey not in proc_by_model[model_name] or p_clamped > proc_by_model[model_name][bkey]:
                proc_by_model[model_name][bkey] = p_clamped

        group_to_vers: dict[str, list[str]] = defaultdict(list)
        if model_meta_rows:
            for row in model_meta_rows:
                mv = (row.get("model_version") or "").strip()
                mg = (row.get("model_group") or "").strip()
                if mv and mg and _extract_effort_label(mv) is not None:
                    group_to_vers[mg].append(mv)

        ver_scores_map = ver_scores or {}
        valid_dates: list[str] = []
        records: list[dict[str, Any]] = []

        for er in eci_rows:
            model_name = (er.get("Model") or "").strip()
            display_name = (er.get("Display name") or model_name).strip()
            off_eci = _safe_float(er.get("eci"))
            if not model_name or off_eci is None:
                continue
            off_eci = max(20.0, min(250.0, off_eci))
            ci_lo = _safe_float(er.get("eci_ci_low"))
            ci_hi = _safe_float(er.get("eci_ci_high"))
            if ci_lo is None:
                ci_lo = max(10.0, off_eci - 2.5)
            else:
                ci_lo = max(10.0, min(250.0, ci_lo))
            if ci_hi is None:
                ci_hi = min(260.0, off_eci + 2.5)
            else:
                ci_hi = max(20.0, min(260.0, ci_hi))

            raw_date = (er.get("date") or "").strip()[:10]
            release_date = raw_date if re.match(r"^20\d{2}-\d{2}-\d{2}$", raw_date) else None
            if release_date:
                valid_dates.append(release_date)

            provider = _normalize_epoch_provider(er.get("Organization") or "", display_name)
            access_grp = (er.get("Accessibility group") or er.get("Model accessibility") or "").lower()
            open_weights = "open" in access_grp

            model_benches = proc_by_model.get(model_name, {})
            vers = [v for v in dict.fromkeys(group_to_vers.get(model_name, [])) if v in ver_scores_map]

            flagship_v: str | None = None
            flagship_eff: str | None = None
            if vers:
                flagship_v = max(
                    vers,
                    key=lambda v: (
                        len(ver_scores_map[v]),
                        -_EFFORT_RANK.get(_extract_effort_label(v) or "", 99),
                    ),
                )
                flagship_eff = _extract_effort_label(flagship_v)

            non_flag_variants: list[dict[str, Any]] = []
            seen_efforts: set[str] = set()
            if flagship_v and flagship_eff:
                ref_bs = dict(model_benches)
                for bkey, bval in ver_scores_map[flagship_v].items():
                    if bkey not in ref_bs or bval > ref_bs[bkey]:
                        ref_bs[bkey] = bval
                seen_efforts.add(flagship_eff)

                sorted_vers = sorted(
                    vers,
                    key=lambda v: (
                        _EFFORT_RANK.get(_extract_effort_label(v) or "", 99),
                        -len(ver_scores_map[v]),
                    ),
                )
                for v in sorted_vers:
                    if v == flagship_v:
                        continue
                    v_eff = _extract_effort_label(v)
                    if not v_eff or v_eff in seen_efforts:
                        continue
                    v_bs = ver_scores_map[v]
                    shared = sorted(b for b in (set(v_bs) & set(ref_bs)) if b in edi_map)
                    if len(shared) < 2:
                        continue
                    v_irt = self.fit_1d_irt(
                        [(v_bs[b], edi_map[b][0], edi_map[b][1]) for b in shared],
                        prior_eci=off_eci,
                        sigma_prior=25.0,
                    )
                    ref_irt = self.fit_1d_irt(
                        [(ref_bs[b], edi_map[b][0], edi_map[b][1]) for b in shared],
                        prior_eci=off_eci,
                        sigma_prior=25.0,
                    )
                    delta = min(0.0, v_irt - ref_irt)
                    tier_eci = round(max(20.0, min(250.0, off_eci + delta)), 2)
                    tier_lo = round(max(10.0, min(250.0, ci_lo + delta)), 2)
                    tier_hi = round(max(20.0, min(260.0, ci_hi + delta)), 2)
                    tier_domains = self._compute_domain_ecis(v_bs, edi_map, prior_eci=tier_eci)
                    tier_name = f"{display_name} ({v_eff})"
                    non_flag_variants.append(
                        {
                            "epoch_model_name": tier_name,
                            "display_name": tier_name,
                            "provider": provider,
                            "release_date": release_date,
                            "open_weights": open_weights,
                            "eci": tier_eci,
                            "eci_ci_low": tier_lo,
                            "eci_ci_high": tier_hi,
                            **tier_domains,
                            "benchmarks_evaluated": max(1, len(v_bs)),
                            "_synthetic_effort_variant": True,
                        }
                    )
                    seen_efforts.add(v_eff)

            has_paren_effort = bool(
                flagship_eff and re.search(rf"\(\s*{re.escape(flagship_eff)}\s*\)\s*$", display_name, re.IGNORECASE)
            )
            if flagship_eff and non_flag_variants and not has_paren_effort:
                flag_name = f"{display_name} ({flagship_eff})"
            else:
                flag_name = display_name

            flag_domains = self._compute_domain_ecis(model_benches, edi_map, prior_eci=off_eci)
            flag_count = len(model_benches) or (len(ver_scores_map[flagship_v]) if flagship_v else 1)
            records.append(
                {
                    "epoch_model_name": flag_name,
                    "display_name": flag_name,
                    "provider": provider,
                    "release_date": release_date,
                    "open_weights": open_weights,
                    "eci": round(off_eci, 2),
                    "eci_ci_low": round(ci_lo, 2),
                    "eci_ci_high": round(ci_hi, 2),
                    **flag_domains,
                    "benchmarks_evaluated": max(1, flag_count),
                }
            )
            records.extend(non_flag_variants)

        if valid_dates:
            self._latest_release = max(valid_dates)
        return records

    def _fetch_from_zip(self) -> list[dict[str, Any]]:
        zbytes = self.request_bytes(self.zip_url, accept="application/zip")
        with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
            names = set(zf.namelist())

            def _load_zip_csv(path: str) -> list[dict[str, str]]:
                return _read_csv_rows(zf.read(path).decode("utf-8", errors="replace"))

            eci_rows = _load_zip_csv("epoch_capabilities_index/eci_scores.csv")
            edi_rows = _load_zip_csv("epoch_capabilities_index/edi_scores.csv")
            processed_rows = _load_zip_csv("epoch_capabilities_index/processed_data_for_eci.csv")
            bmeta_rows = _load_zip_csv("benchmark_metadata.csv") if "benchmark_metadata.csv" in names else []
            mmeta_rows = _load_zip_csv("model_metadata.csv") if "model_metadata.csv" in names else []

            ver_scores: dict[str, dict[str, float]] = defaultdict(dict)
            for bm in bmeta_rows:
                if (bm.get("in_eci") or "").strip().lower() != "true":
                    continue
                bname = (bm.get("benchmark") or "").strip()
                sf = (bm.get("source_file") or "").strip()
                scol = (bm.get("score_column") or "").strip()
                if not bname or not sf or not scol or sf not in names:
                    continue
                scale = _safe_float(bm.get("scale"))
                if scale is None:
                    scale = 1.0
                rand_b = _safe_float(bm.get("random_baseline")) or 0.0
                ceil_v = _safe_float(bm.get("score_ceiling"))
                if ceil_v is None or ceil_v <= rand_b:
                    ceil_v = 1.0
                denom = ceil_v - rand_b
                if denom <= 0:
                    continue
                bkey = _norm_bench_key(bname)
                for row in _load_zip_csv(sf):
                    mv = (row.get("Model version") or row.get("model_version") or "").strip()
                    if not mv:
                        continue
                    raw_s = _safe_float(row.get(scol))
                    if raw_s is None:
                        continue
                    rescaled = max(0.0, min(1.0, (raw_s * scale - rand_b) / denom))
                    if bkey not in ver_scores[mv] or rescaled > ver_scores[mv][bkey]:
                        ver_scores[mv][bkey] = rescaled

        return self._parse_epoch_tables(
            eci_rows=eci_rows,
            edi_rows=edi_rows,
            processed_rows=processed_rows,
            benchmark_meta_rows=bmeta_rows,
            model_meta_rows=mmeta_rows,
            ver_scores=ver_scores,
        )

    def _fetch_from_csvs(self) -> list[dict[str, Any]]:
        eci_rows = _read_csv_rows(self.request_text(self.eci_csv_url, accept="text/csv"))
        edi_rows = _read_csv_rows(self.request_text(self.edi_csv_url, accept="text/csv"))
        processed_rows = _read_csv_rows(self.request_text(self.processed_csv_url, accept="text/csv"))
        return self._parse_epoch_tables(
            eci_rows=eci_rows,
            edi_rows=edi_rows,
            processed_rows=processed_rows,
        )

    def _load_tracked_families(self, resolver: EntityResolver | None) -> set[tuple[str, str]]:
        families: set[tuple[str, str]] = set()
        if resolver is not None:
            for cid, meta in resolver.canonical_models.items():
                prov = str(meta.get("provider") or "Unknown")
                for key_src in (cid, meta.get("display_name") or ""):
                    fk = model_family_key(str(key_src), prov)
                    if fk:
                        families.add((prov, fk))

        raw_root = self.raw_dir.parent
        source_fields = (
            ("artificial_analysis", ("model_name", "display_name"), "provider"),
            ("arena", ("arena_model_id", "display_name"), "organization"),
            ("vals", ("vals_model_name", "display_name"), "provider"),
        )
        for src_key, name_fields, prov_field in source_fields:
            snap_path = raw_root / src_key / "latest.json"
            if not snap_path.exists():
                continue
            try:
                snap = json.loads(snap_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            for item in snap.get("models", []):
                raw_name = ""
                for nf in name_fields:
                    val = str(item.get(nf) or "").strip()
                    if val:
                        raw_name = val
                        break
                if not raw_name:
                    continue
                prov = _infer_provider(raw_name, str(item.get(prov_field) or "Unknown"))
                fk = model_family_key(raw_name, prov)
                if fk:
                    families.add((prov, fk))
        return families

    def _load_tracked_effort_keys(self) -> tuple[bool, set[tuple[str, str, str]]]:
        effort_keys: set[tuple[str, str, str]] = set()
        raw_root = self.raw_dir.parent
        source_fields = (
            ("artificial_analysis", ("model_name", "display_name"), "provider"),
            ("arena", ("arena_model_id", "display_name"), "organization"),
            ("vals", ("vals_model_name", "display_name"), "provider"),
        )
        has_sibling_snapshots = False
        for src_key, name_fields, prov_field in source_fields:
            snap_path = raw_root / src_key / "latest.json"
            if not snap_path.exists():
                continue
            has_sibling_snapshots = True
            try:
                snap = json.loads(snap_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            for item in snap.get("models", []):
                raw_name = ""
                for nf in name_fields:
                    val = str(item.get(nf) or "").strip()
                    if val:
                        raw_name = val
                        break
                if not raw_name:
                    continue
                prov = _infer_provider(raw_name, str(item.get(prov_field) or "Unknown"))
                fk = model_family_key(raw_name, prov)
                if fk:
                    eff, _ = _infer_effort_and_mode(raw_name)
                    effort_keys.add((prov, fk, eff))
        return has_sibling_snapshots, effort_keys

    def _filter_live_models(self, models: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not models:
            return []
        resolver: EntityResolver | None = None
        try:
            resolver = EntityResolver()
        except Exception:
            resolver = None

        tracked_families = self._load_tracked_families(resolver)
        has_sibling_snapshots, tracked_effort_keys = self._load_tracked_effort_keys()
        kept: list[dict[str, Any]] = []
        for m in models:
            is_synthetic = bool(m.pop("_synthetic_effort_variant", False))
            rdate = str(m.get("release_date") or "")[:10]
            name = str(m.get("epoch_model_name") or m.get("display_name") or "")
            prov = str(m.get("provider") or "Unknown")
            fk = model_family_key(name, prov)
            in_resolver = False
            if resolver is not None and name:
                _, tier, _ = resolver.resolve("epoch", name, prov, auto_promote=False)
                in_resolver = tier != "tier3_quarantine"

            if is_synthetic:
                if not has_sibling_snapshots:
                    if rdate >= "2026-01-01":
                        kept.append(m)
                    continue
                eff, _ = _infer_effort_and_mode(name)
                if in_resolver or (fk and (prov, fk, eff) in tracked_effort_keys):
                    kept.append(m)
                continue

            if rdate >= "2026-01-01" or in_resolver or (fk and (prov, fk) in tracked_families):
                kept.append(m)
        return kept

    def fetch_live_models(self) -> list[dict[str, Any]]:
        if self.offline_mode:
            raise ConnectionError("Offline mode active; skipping Epoch AI live fetch")

        raw_models: list[dict[str, Any]] = []
        last_err: Exception | None = None
        for loader in (self._fetch_from_zip, self._fetch_from_csvs):
            try:
                raw_models = loader()
                if raw_models:
                    break
            except Exception as exc:
                last_err = exc
                continue
        if not raw_models:
            raise RuntimeError(f"Could not fetch Epoch AI ECI data from any live endpoint: {last_err}")
        return self._filter_live_models(raw_models)


if __name__ == "__main__":
    fetcher = EpochFetcher()
    result = fetcher.run()
    print(f"[epoch] Status={result['fetch_status']} Models={len(result['models'])}")
