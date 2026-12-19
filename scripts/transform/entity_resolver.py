"""3-Tier Cross-Benchmark Entity Resolution Engine."""

from __future__ import annotations
from datetime import datetime, timezone
import difflib
import json
import re
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[2]
ALIASES_PATH = ROOT_DIR / "data" / "registry" / "model_aliases.json"
UNMATCHED_PATH = ROOT_DIR / "data" / "registry" / "unmatched_models.json"

_DATE_SUFFIX_RE = re.compile(r"-202\d{3,5}$")
_YYYYMMDD_SUFFIX_RE = re.compile(r"-202\d{3,5}$")
_PAREN_MMDD_RE = re.compile(
    r"(?:,\s*(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?=\s*\))|\(\s*(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\s*\))"
)
_INLINE_DATE_RE = re.compile(r"-(?:202\d-\d{2}-\d{2}|202\d{5})(?=-|$)")
_EFFORT_NOISE_RE = re.compile(
    r"-(?:thinking-auto|thinking-\d+k|effort|preview)(?=-|$)",
    re.IGNORECASE,
)
_PREVIEW_TOKEN_RE = re.compile(r"(?:^|[^a-z0-9])preview(?:$|[^a-z0-9])", re.IGNORECASE)
_MODEL_FAMILY_NOISE_RE = re.compile(
    r"-(?:thinking-auto|thinking-\d+k|effort)(?=-|$)",
    re.IGNORECASE,
)
_WITH_FALLBACK_RE = re.compile(r"(?:\s*,\s*default\s+fallback|\s+with\s+fallback)\b", re.IGNORECASE)
_REASONING_TAG_RE = re.compile(
    r"\s*\((?:reasoning|thinking|preview|with fallback)\)\s*",
    re.IGNORECASE,
)
_MODEL_FAMILY_TAG_RE = re.compile(
    r"\s*\((?:reasoning|thinking|with fallback)\)\s*",
    re.IGNORECASE,
)
_VENDOR_PREFIX_RE = re.compile(
    r"^(?:(?:openai|anthropic|google|meta|alibaba|xai|zai|xiaomi|minimax|nvidia|thinking-machines|thinking_machines|tencent|cohere|allenai|microsoft|amazon|stepfun|upstage|liquid|ibm)[/-]|(?:qwen|deepseek|mistral|mistralai|moonshot|moonshotai)/)",
    re.IGNORECASE,
)
_ORG_SLUG_PREFIX_RE = re.compile(
    r"^(?:openai|anthropic|google|meta|deepseek|xai|zai|z-ai|xiaomi|minimax|nvidia|thinking-machines|thinking_machines|tencent|cohere|allenai|microsoft|amazon|stepfun|upstage|liquid-ai|liquid|ibm|alibaba|mistral-ai|moonshot-ai|moonshot|reflection-ai|reflection|sapiens-ai|china-mobile|lg-ai-research|ai21-labs|ai21|ifm|inclusionai|inception|sk-telecom|joy-future-academy|ai9stars|naver|multiverse-computing|prime-intellect|nex-agi|openbmb|sarvam|swiss-ai-initiative|longcat|trillion-labs|motif-technologies|nous-research)-",
    re.IGNORECASE,
)
_EFFORT_SUFFIX_RE = re.compile(
    r"-(?:max|xhigh|high|medium|low|minimal|none|non-reasoning|standard)$"
)
_EFFORT_TOKENS = frozenset({"max", "xhigh", "high", "medium", "low", "minimal", "none", "standard"})
_CODENAME_TOKENS = frozenset({
    "argon", "carbon", "neon", "helium", "hydrogen",
    "astra", "sol", "terra", "luna",
    "opus", "sonnet", "haiku", "fable",
    "spark", "ember", "glimmer", "wonder",
    "flash", "pro", "mini", "nano", "lite", "ultra",
    "coder", "code", "scout", "maverick", "chat",
})
_STEALTH_PROVIDERS = frozenset({"stealth lab", "stealth", "anonymous", "unknown", ""})

_PROVIDER_HINTS: tuple[tuple[tuple[str | re.Pattern[str], ...], str], ...] = (
    (("claude", "anthropic"), "Anthropic"),
    (("gpt-", "gpt-oss", "o1-", "o3-", "o4-", "openai", "codex", re.compile(r"(?:^|[\s/])o3(?=$|[\s(\-])", re.IGNORECASE)), "OpenAI"),
    (("gemini", "gemma", "google"), "Google"),
    (("inkling", "thinking-machines", "thinking machines"), "Thinking Machines"),
    (("a.x-", "a.x ", "sk telecom"), "SK Telecom"),
    (("joyai", "joy future"), "Joy Future Academy"),
    ((re.compile(r"\bhermes\b", re.IGNORECASE), "nous research"), "Nous Research"),
    (("hypernova", "multiverse computing"), "Multiverse Computing"),
    (("muse", "llama", "meta", "wonder"), "Meta"),
    (("hy4", "hy3", "hunyuan", "tencent"), "Tencent"),
    (("deepseek",), "DeepSeek"),
    (("qwen", "qwq", "alibaba"), "Alibaba"),
    (("glm", "z.ai", "zai"), "Z.AI"),
    (("mimo", "xiaomi"), "Xiaomi"),
    (("minimax",), "MiniMax"),
    (("kimi", "moonshot"), "Moonshot AI"),
    (("grok", "xai", "spacexai"), "xAI"),
    (("mistral", "pixtral", "codestral", "magistral", "ministral"), "Mistral AI"),
    (("nemotron", "nvidia"), "NVIDIA"),
    (("mercury", "inception"), "Inception"),
    (("step-", "step "), "StepFun"),
    (("nova", re.compile(r"\bergo\b", re.IGNORECASE), "amazon"), "Amazon"),
    (("command", "aya", "north ", "north-", "cohere"), "Cohere"),
    (("phi-", "microsoft"), "Microsoft"),
    (("solar", "upstage"), "Upstage"),
    (("agnes", "sapiens"), "Sapiens AI"),
    (("nanbeige",), "Nanbeige"),
    (("apodex",), "Apodex"),
    (("jt-", "china mobile"), "China Mobile"),
    (("inclusionai", re.compile(r"\b(?:ling|ring)\b", re.IGNORECASE)), "InclusionAI"),
    (("k2 horizon",), "IFM"),
    ((re.compile(r"\bbeam\b", re.IGNORECASE), "reflection"), "Reflection AI"),
    (("falcon", "tii"), "TII"),
    (("jamba", "ai21"), "AI21 Labs"),
    (("molmo", "olmo", "allenai", "allen institute for ai"), "AllenAI"),
    (("granite", "ibm"), "IBM"),
    (("lfm", "liquid"), "Liquid AI"),
    (("ernie", "baidu"), "Baidu"),
    (("yi-", "01.ai"), "01.AI"),
    (("doubao", "seed-", "bytedance"), "ByteDance"),
    (("exaone",), "LG AI Research"),
    (("sonar", "r1-1776", "perplexity"), "Perplexity"),
    (("g9v3", "ai9stars"), "AI9Stars"),
    (("hyperclova", "naver"), "Naver"),
    (("intellect-", "prime intellect"), "Prime Intellect"),
    (("nex-n", "nex agi"), "Nex AGI"),
    (("minicpm", "openbmb"), "OpenBMB"),
    (("sarvam",), "Sarvam"),
    (("apertus", "swiss ai"), "Swiss AI Initiative"),
    (("longcat",), "LongCat"),
    ((re.compile(r"\btri-\d", re.IGNORECASE), "trillion labs"), "Trillion Labs"),
    ((re.compile(r"\bmotif-", re.IGNORECASE), "motif technologies"), "Motif Technologies"),
)

_PROVIDER_ALIASES: dict[str, str] = {
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "google": "Google",
    "google deepmind": "Google",
    "meta": "Meta",
    "meta ai": "Meta",
    "meta-llama": "Meta",
    "deepseek": "DeepSeek",
    "deepseek-ai": "DeepSeek",
    "alibaba": "Alibaba",
    "alibaba cloud": "Alibaba",
    "qwen": "Alibaba",
    "xiaomi": "Xiaomi",
    "minimax": "MiniMax",
    "tencent": "Tencent",
    "nvidia": "NVIDIA",
    "abacus.ai": "NVIDIA",
    "abacus ai": "NVIDIA",
    "cohere": "Cohere",
    "upstage": "Upstage",
    "ibm": "IBM",
    "stepfun": "StepFun",
    "thinky": "Thinking Machines",
    "sapiens ai": "Sapiens AI",
    "china mobile": "China Mobile",
    "lg ai research": "LG AI Research",
    "nanbeige": "Nanbeige",
    "apodex": "Apodex",
    "inclusionai": "InclusionAI",
    "ifm": "IFM",
    "institute of foundation models": "IFM",
    "mistral": "Mistral AI",
    "mistral ai": "Mistral AI",
    "mistralai": "Mistral AI",
    "moonshot": "Moonshot AI",
    "moonshot ai": "Moonshot AI",
    "moonshotai": "Moonshot AI",
    "kimi": "Moonshot AI",
    "z.ai": "Z.AI",
    "z.ai (zhipu ai)": "Z.AI",
    "zhipu ai": "Z.AI",
    "zai": "Z.AI",
    "zai-org": "Z.AI",
    "thudm": "Z.AI",
    "z ai": "Z.AI",
    "zhipu": "Z.AI",
    "x.ai": "xAI",
    "xai": "xAI",
    "spacexai": "xAI",
    "thinking machines": "Thinking Machines",
    "thinking-machines": "Thinking Machines",
    "reflection": "Reflection AI",
    "reflection ai": "Reflection AI",
    "inception": "Inception",
    "mercury": "Inception",
    "wonder": "Meta",
    "baidu": "Baidu",
    "bytedance": "ByteDance",
    "01.ai": "01.AI",
    "01-ai": "01.AI",
    "tii": "TII",
    "technology innovation institute": "TII",
    "allenai": "AllenAI",
    "allen institute for ai": "AllenAI",
    "ai21": "AI21 Labs",
    "ai21 labs": "AI21 Labs",
    "liquid": "Liquid AI",
    "liquid ai": "Liquid AI",
    "microsoft": "Microsoft",
    "microsoft research": "Microsoft",
    "amazon": "Amazon",
    "perplexity": "Perplexity",
    "sk telecom": "SK Telecom",
    "sk-telecom": "SK Telecom",
    "skt": "SK Telecom",
    "joy future academy": "Joy Future Academy",
    "joy ai": "Joy Future Academy",
    "joy-ai": "Joy Future Academy",
    "nous research": "Nous Research",
    "nousresearch": "Nous Research",
    "ai9stars": "AI9Stars",
    "naver": "Naver",
    "multiverse computing": "Multiverse Computing",
    "prime intellect": "Prime Intellect",
    "nex agi": "Nex AGI",
    "openbmb": "OpenBMB",
    "sarvam": "Sarvam",
    "sarvam ai": "Sarvam",
    "swiss ai initiative": "Swiss AI Initiative",
    "longcat": "LongCat",
    "trillion labs": "Trillion Labs",
    "motif technologies": "Motif Technologies",
}

_PROVIDER_CANONICAL_PREFIX: dict[str, str] = {
    "Mistral AI": "mistral",
    "Moonshot AI": "moonshot",
    "Z.AI": "zai",
    "Thinking Machines": "thinking-machines",
    "Reflection AI": "reflection",
    "Sapiens AI": "sapiens-ai",
    "China Mobile": "china-mobile",
    "LG AI Research": "lg-ai-research",
    "Liquid AI": "liquid",
    "AI21 Labs": "ai21",
    "Alibaba": "alibaba",
}


def canonical_provider_prefix(provider: str) -> str:
    if provider in _PROVIDER_CANONICAL_PREFIX:
        return _PROVIDER_CANONICAL_PREFIX[provider]
    return re.sub(r"[^a-z0-9]+", "-", provider.lower()).strip("-")


def is_stealth_model(provider: str, raw_name: str = "") -> bool:
    prov_norm = (provider or "").strip().lower()
    if prov_norm in _STEALTH_PROVIDERS:
        return True
    lowered_name = (raw_name or "").strip().lower()
    return lowered_name.startswith(("stealth-", "stealth ", "anonymous-", "anonymous "))


def normalize_slug(raw_name: str) -> str:
    """Deterministic Tier 2 slug normalizer stripping date stamps, vendor prefixes, and generic non-effort tags."""
    cleaned = raw_name.strip()
    cleaned = _VENDOR_PREFIX_RE.sub("", cleaned)
    cleaned = _WITH_FALLBACK_RE.sub("", cleaned)
    cleaned = _REASONING_TAG_RE.sub("", cleaned)
    cleaned = _PAREN_MMDD_RE.sub("", cleaned)
    slug = re.sub(r"[^a-z0-9]+", "-", cleaned.lower()).strip("-")
    slug = _INLINE_DATE_RE.sub("", slug)
    slug = _EFFORT_NOISE_RE.sub("", slug)
    slug = _DATE_SUFFIX_RE.sub("", slug)
    slug = re.sub(r"-+", "-", slug).strip("-")
    return slug


def _is_preview_text(text: str) -> bool:
    """Returns True if the model identifier explicitly marks a preview release."""
    return bool(_PREVIEW_TOKEN_RE.search(text or ""))


def _v1_base_slug(raw_name: str, provider: str = "") -> str:
    """Normalizes slug with provider prefix and optional standalone v1.0 suffix stripped."""
    slug = normalize_slug(raw_name)
    if provider and provider != "Unknown":
        prefixes: list[str] = [canonical_provider_prefix(provider)]
        raw_p = re.sub(r"[^a-z0-9]+", "-", provider.lower()).strip("-")
        if raw_p not in prefixes:
            prefixes.append(raw_p)
        for pfx in prefixes:
            if pfx and slug.startswith(pfx + "-") and len(slug) > len(pfx) + 1:
                slug = slug[len(pfx) + 1 :]
                break
    m_eff = _EFFORT_SUFFIX_RE.search(slug)
    eff = m_eff.group(0) if m_eff else ""
    core = slug[: m_eff.start()] if m_eff else slug
    if core.endswith("-1-0"):
        prefix = core[:-4]
        if prefix and not re.search(r"\d", prefix):
            core = prefix
    return core + eff


def model_family_key(name_or_slug: str, provider: str = "") -> str:
    """Returns a compact alphanumeric base-family key stripping provider prefixes, dates, and trailing effort tiers."""
    cleaned = _VENDOR_PREFIX_RE.sub("", (name_or_slug or "").strip())
    cleaned = _WITH_FALLBACK_RE.sub("", cleaned)
    cleaned = _MODEL_FAMILY_TAG_RE.sub("", cleaned)
    slug = re.sub(r"[^a-z0-9]+", "-", cleaned.lower()).strip("-")
    slug = _INLINE_DATE_RE.sub("", slug)
    slug = _MODEL_FAMILY_NOISE_RE.sub("", slug)
    slug = _YYYYMMDD_SUFFIX_RE.sub("", slug)
    slug = re.sub(r"-+", "-", slug).strip("-")
    slug = _EFFORT_SUFFIX_RE.sub("", slug)

    prefixes: list[str] = []
    if provider:
        prefixes.append(canonical_provider_prefix(provider))
        raw_p = re.sub(r"[^a-z0-9]+", "-", provider.lower()).strip("-")
        if raw_p not in prefixes:
            prefixes.append(raw_p)
    for pfx in prefixes:
        if pfx and slug.startswith(pfx + "-") and len(slug) > len(pfx) + 1:
            slug = slug[len(pfx) + 1 :]
            break
    else:
        stripped = _ORG_SLUG_PREFIX_RE.sub("", slug)
        if stripped:
            slug = stripped

    return re.sub(r"[^a-z0-9]", "", slug)


def release_family_key(name_or_slug: str, provider: str = "") -> str:
    """Returns a broader family key stripping release-stage tags (beta/alpha/preview/reasoning) for date inheritance."""
    slug = normalize_slug(name_or_slug)
    prefixes: list[str] = []
    if provider:
        prefixes.append(canonical_provider_prefix(provider))
        raw_p = re.sub(r"[^a-z0-9]+", "-", provider.lower()).strip("-")
        if raw_p not in prefixes:
            prefixes.append(raw_p)
    for pfx in prefixes:
        if pfx and slug.startswith(pfx + "-") and len(slug) > len(pfx) + 1:
            slug = slug[len(pfx) + 1 :]
            break
    else:
        stripped = _ORG_SLUG_PREFIX_RE.sub("", slug)
        if stripped:
            slug = stripped

    stage_re = re.compile(
        r"-(?:beta|alpha|preview|rc|exp|reasoning|thinking|non-reasoning|standard|xhigh|high|low|minimal|none)(?:-\d+)?$"
    )
    while True:
        nxt = stage_re.sub("", slug)
        if nxt == slug and "mistral" not in slug and slug.endswith("-medium"):
            nxt = slug[: -len("-medium")]
        if nxt == slug and "qwen" not in slug and slug.endswith("-max"):
            nxt = slug[: -len("-max")]
        if nxt == slug or not nxt:
            break
        slug = nxt
    return re.sub(r"[^a-z0-9]", "", slug)


def _extract_explicit_date(raw_name: str, default_date: str | None = None) -> tuple[str | None, bool]:
    """Extracts an explicit YYYY-MM-DD / YYYYMMDD (verified=True) or (MMDD) (verified=False) date stamp."""
    s = raw_name or ""
    m_iso = re.search(r"(202\d-\d{2}-\d{2})", s)
    if m_iso:
        try:
            datetime.strptime(m_iso.group(1), "%Y-%m-%d")
            return m_iso.group(1), True
        except ValueError:
            pass
    m_8 = re.search(r"(202\d)(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])", s)
    if m_8:
        cand = f"{m_8.group(1)}-{m_8.group(2)}-{m_8.group(3)}"
        try:
            datetime.strptime(cand, "%Y-%m-%d")
            return cand, True
        except ValueError:
            pass
    ref_date = default_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    m_mmdd = re.search(r"\((?:[^)]*[,\s])?(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])\s*\)", s)
    if m_mmdd and len(ref_date) >= 4 and ref_date[:4].isdigit():
        yr = int(ref_date[:4])
        mm = int(m_mmdd.group(1))
        dd = int(m_mmdd.group(2))
        for cand_yr in (yr, yr - 1):
            try:
                cand_dt = datetime(cand_yr, mm, dd).strftime("%Y-%m-%d")
                if cand_dt <= ref_date[:10]:
                    return cand_dt, False
            except ValueError:
                continue
    return None, False


def _slug_signature(slug: str) -> tuple[tuple[str, ...], frozenset[str], frozenset[str]]:
    """Extracts numeric version, effort, and codename tokens so distinct variants never fuzzy-collide."""
    parts = slug.split("-")
    nums = tuple(re.findall(r"\d+", slug))
    efforts = frozenset(p for p in parts if p in _EFFORT_TOKENS)
    codenames = frozenset(p for p in parts if p in _CODENAME_TOKENS)
    return nums, efforts, codenames


_CHECKPOINT_STAMP_RE = re.compile(
    r"(?:^|[^a-z0-9])((?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])|2[4-9](?:0[1-9]|1[0-2]))(?=$|[^a-z0-9])"
)


def _extract_checkpoint_stamp(text: str) -> str | None:
    """Extracts a standalone 4-digit MMDD or YYMM checkpoint token (excluding 202x years)."""
    for m in _CHECKPOINT_STAMP_RE.finditer((text or "").lower()):
        tok = m.group(1)
        if not tok.startswith("20"):
            return tok
    return None


def _has_conflicting_checkpoint(raw_name: str, candidate_id: str) -> bool:
    raw_cp = _extract_checkpoint_stamp(raw_name)
    cand_cp = _extract_checkpoint_stamp(candidate_id)
    return bool(raw_cp and cand_cp and raw_cp != cand_cp)


def _infer_provider(raw_name: str, provider: str) -> str:
    prov_clean = (provider or "").strip()
    if prov_clean and prov_clean.lower() != "unknown" and not prov_clean.startswith("$") and re.search(r"[a-zA-Z]", prov_clean):
        direct = _PROVIDER_ALIASES.get(prov_clean.lower())
        if direct:
            return direct
        if "," in prov_clean:
            first_part = prov_clean.split(",", 1)[0].strip()
            if first_part:
                return _PROVIDER_ALIASES.get(first_part.lower(), first_part)
        return prov_clean
    # Strip trailing ", Based on <base model>" clauses so derivative models are not attributed to base-model vendors
    base_name = re.sub(r",?\s+based\s+on\s+.*$", "", raw_name or "", flags=re.IGNORECASE).strip()
    lowered = base_name.lower()
    for matchers, canonical_provider in _PROVIDER_HINTS:
        for tok in matchers:
            if isinstance(tok, re.Pattern):
                if tok.search(lowered):
                    return canonical_provider
            elif tok in lowered:
                return canonical_provider
    return "Unknown"


def _infer_effort_and_mode(raw_name: str) -> tuple[str, str]:
    lowered = raw_name.lower().strip()
    if re.search(r"\bnon[-_\s]?reasoning\b", lowered):
        return "standard", "non_reasoning"

    paren_tokens: set[str] = set()
    for group in re.findall(r"\(([^)]+)\)", lowered):
        paren_tokens.update(re.findall(r"[a-z0-9]+", group))

    stripped = _REASONING_TAG_RE.sub("", _WITH_FALLBACK_RE.sub("", lowered))
    stripped = re.sub(r"\([^)]*\)", "", stripped).strip()
    stripped = re.sub(r"[-_\s]+(?:202\d{3,5}|\d{4}|preview|effort|\d+k)$", "", stripped).strip()
    tail_match = re.search(r"(?:^|[-_\s])([a-z0-9]+)$", stripped)
    tail_tokens: set[str] = {tail_match.group(1)} if tail_match else set()
    if tail_tokens == {"medium"} and re.search(r"\bmistral\s+medium$", stripped):
        tail_tokens = set()

    tokens = paren_tokens | tail_tokens
    if "none" in tokens:
        return "standard", "non_reasoning"
    if "xhigh" in tokens:
        return "xhigh", "reasoning"
    if "max" in tokens:
        return "max", "reasoning"
    if "high" in tokens:
        return "high", "reasoning"
    if "medium" in tokens:
        return "medium", "reasoning"
    if "low" in tokens:
        return "low", "hybrid"
    if "minimal" in tokens:
        return "minimal", "hybrid"
    if "reasoning" in tokens or "thinking" in tokens:
        return "high", "reasoning"
    return "standard", "standard"


def _infer_family_metadata(
    canonical_models: dict[str, dict[str, Any]],
    auto_cid: str,
    raw_name: str,
    provider: str = "",
    default_date: str | None = None,
) -> dict[str, Any]:
    """Infers release date, open-weights/license, and context window from raw name or same-family sibling."""
    explicit_date, explicit_verified = _extract_explicit_date(raw_name, default_date=default_date)

    target_keys = {model_family_key(raw_name, provider), model_family_key(auto_cid, provider)} - {""}
    target_release_keys = {release_family_key(raw_name, provider), release_family_key(auto_cid, provider)} - {""}
    verified_sibling_dates: list[str] = []
    unverified_sibling_dates: list[str] = []
    release_family_dates: list[str] = []
    sibling_open_weights = False
    sibling_licenses: list[str] = []
    sibling_contexts: list[int] = []

    for cid, entry in canonical_models.items():
        if provider and entry.get("provider") and entry["provider"] != provider:
            continue
        entry_prov = entry.get("provider", "")
        cand_keys = {
            model_family_key(cid, entry_prov),
            model_family_key(entry.get("display_name", ""), entry_prov),
        }
        is_entry_verified = bool(entry.get("metadata_verified", not entry.get("auto_promoted", False)))
        if target_keys & cand_keys:
            if entry.get("release_date"):
                if is_entry_verified:
                    verified_sibling_dates.append(str(entry["release_date"]))
                else:
                    unverified_sibling_dates.append(str(entry["release_date"]))
            if entry.get("is_open_weights"):
                sibling_open_weights = True
                lic = str(entry.get("license") or "").strip()
                if lic and lic.lower() not in ("proprietary", "commercial"):
                    sibling_licenses.append(lic)
            if entry.get("context_window"):
                sibling_contexts.append(int(entry["context_window"]))
        elif not explicit_date and target_release_keys:
            cand_rel_keys = {
                release_family_key(cid, entry_prov),
                release_family_key(entry.get("display_name", ""), entry_prov),
            }
            if (target_release_keys & cand_rel_keys) and entry.get("release_date"):
                has_explicit_stamp = _extract_explicit_date(entry.get("display_name", ""), default_date=default_date)[0] is not None
                if is_entry_verified or has_explicit_stamp:
                    release_family_dates.append(str(entry["release_date"]))

    if explicit_date:
        release_date: str | None = explicit_date
        metadata_verified = explicit_verified
    elif verified_sibling_dates:
        # Sibling-inherited date remains an inference so direct upstream verification can upgrade it
        release_date = min(verified_sibling_dates)
        metadata_verified = False
    elif unverified_sibling_dates:
        release_date = min(unverified_sibling_dates)
        metadata_verified = False
    elif release_family_dates:
        release_date = min(release_family_dates)
        metadata_verified = False
    else:
        release_date = default_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        metadata_verified = False

    return {
        "release_date": release_date,
        "is_open_weights": sibling_open_weights,
        "license": sibling_licenses[0] if sibling_open_weights and sibling_licenses else "Proprietary",
        "context_window": max(sibling_contexts) if sibling_contexts else 128000,
        "metadata_verified": metadata_verified,
    }


def format_display_name(raw_name: str, provider: str = "") -> str:
    """Formats raw lowercase slugs (e.g. gpt-5.2-codex, kimi-k2.7-code) cleanly without mutating curated names."""
    cleaned = _REASONING_TAG_RE.sub("", _WITH_FALLBACK_RE.sub("", (raw_name or "").strip())).strip()
    if not cleaned:
        return cleaned
    lowered = cleaned.lower()
    if lowered.startswith("gpt-oss"):
        return cleaned
    # Preserve names that are already human-formatted (contain whitespace or uppercase characters)
    if " " in cleaned or cleaned != lowered:
        return cleaned
    if "-" not in cleaned and "_" not in cleaned and "/" not in cleaned:
        return cleaned

    stripped = _VENDOR_PREFIX_RE.sub("", cleaned).replace("_", "-")
    parts = [p for p in stripped.split("-") if p]
    if not parts:
        return cleaned

    effort_suffix = ""
    effort_labels = {
        "max": "Max",
        "xhigh": "xHigh",
        "high": "High",
        "low": "Low",
        "minimal": "Minimal",
        "non-reasoning": "Non-Reasoning",
    }
    if len(parts) >= 2 and parts[-1] in effort_labels:
        effort_suffix = f" ({effort_labels[parts.pop()]})"
    elif len(parts) >= 2 and parts[-1] == "medium" and not (len(parts) >= 2 and parts[0] == "mistral" and parts[1] == "medium"):
        effort_suffix = " (Medium)"
    elif len(parts) >= 3 and parts[-2:] == ["non", "reasoning"]:
        parts = parts[:-2]
        effort_suffix = " (Non-Reasoning)"

    _TOKEN_UPPER = {
        "gpt": "GPT",
        "glm": "GLM",
        "ai": "AI",
        "vl": "VL",
        "r1": "R1",
        "r2": "R2",
        "jt": "JT",
        "exaone": "EXAONE",
        "deepseek": "DeepSeek",
        "codex": "Codex",
        "oss": "OSS",
        "hf": "HF",
        "nvfp4": "NVFP4",
    }

    def _cap_tok(tok: str) -> str:
        t = tok.lower()
        if t in _TOKEN_UPPER:
            return _TOKEN_UPPER[t]
        if re.match(r"^(?:o\d+|v\d.*)$", t):
            return t if t.startswith("o") else t.upper()
        if re.match(r"^a?\d+(?:\.\d+)?[bkm]$", t):
            return t.upper()
        if t.startswith("qwen"):
            return "Qwen" + t[4:]
        if re.match(r"^k\d", t):
            return "K" + t[1:]
        if re.match(r"^\d+(?:\.\d+)?$", t):
            return t
        return t.capitalize()

    formatted_tokens = [_cap_tok(p) for p in parts]
    # Use idiomatic hyphenation for families like GPT-5.2-Codex, GLM-5.2, Qwen3.6-27B
    if len(formatted_tokens) >= 2 and formatted_tokens[0] in ("GPT", "GLM", "DeepSeek-R1") and re.match(r"^\d", formatted_tokens[1]):
        body = "-".join(formatted_tokens)
    elif len(formatted_tokens) >= 2 and formatted_tokens[0].startswith("Qwen") and re.match(r"^\d+(?:\.\d+)?[BKM]$", formatted_tokens[1]):
        body = "-".join(formatted_tokens[:2]) + (f" {' '.join(formatted_tokens[2:])}" if len(formatted_tokens) > 2 else "")
    else:
        body = " ".join(formatted_tokens)
    return f"{body}{effort_suffix}"


class EntityResolver:
    """Resolves heterogeneous source model names into canonical model IDs via a 3-tier pipeline."""

    def __init__(self, aliases_path: Path | None = None) -> None:
        self.aliases_path = aliases_path or ALIASES_PATH
        raw = json.loads(self.aliases_path.read_text(encoding="utf-8"))
        self.registry_version: str = raw.get("registry_version") or raw.get("schema_version") or "1.1.0"
        self.registry_updated_at: str = raw.get("updated_at", "2026-11-10T18:00:00Z")
        self.canonical_models: dict[str, dict[str, Any]] = {}
        self.exact_lookup: dict[str, dict[str, str]] = {
            "artificial_analysis": {},
            "epoch": {},
            "arena": {},
            "vals": {},
        }
        self.normalized_lookup: dict[str, str] = {}
        self.preview_normalized_lookup: dict[str, str] = {}
        self.v1_base_lookup: dict[tuple[str, str], str] = {}
        self.preview_v1_base_lookup: dict[tuple[str, str], str] = {}
        self.auto_promoted_ids: set[str] = set()
        self.registry_dirty: bool = False

        for entry in raw.get("models", []):
            cid = entry["canonical_id"]
            if cid in self.canonical_models:
                raise ValueError(f"Duplicate canonical_id in registry: {cid}")
            self.canonical_models[cid] = entry
            prov = str(entry.get("provider") or "Unknown")
            norm_map = self.preview_normalized_lookup if _is_preview_text(cid) else self.normalized_lookup
            norm_map.setdefault(cid, cid)
            self._index_canonical_keys(cid, cid, prov)
            self._index_canonical_keys(cid, entry["display_name"], prov)

            for src_key, alias_list in entry.get("aliases", {}).items():
                for alias in alias_list:
                    lowered = alias.strip().lower()
                    if lowered in self.exact_lookup.get(src_key, {}) and self.exact_lookup[src_key][lowered] != cid:
                        raise ValueError(f"Duplicate alias '{alias}' in source '{src_key}'")
                    self.exact_lookup.setdefault(src_key, {})[lowered] = cid
                    self._index_canonical_keys(cid, alias, prov)

        self.unmatched_queue: list[dict[str, Any]] = []

    def _index_canonical_keys(self, cid: str, raw_name: str, provider: str) -> None:
        is_preview_canon = _is_preview_text(cid)
        norm_map = self.preview_normalized_lookup if is_preview_canon else self.normalized_lookup
        v1_map = self.preview_v1_base_lookup if is_preview_canon else self.v1_base_lookup
        norm = normalize_slug(raw_name)
        if norm:
            norm_map.setdefault(norm, cid)
        if provider and provider != "Unknown":
            v1_slug = _v1_base_slug(raw_name, provider)
            if v1_slug:
                v1_map.setdefault((provider, v1_slug), cid)

    def _record_alias(self, cid: str, source_key: str, raw_name: str) -> None:
        entry = self.canonical_models.get(cid)
        if not entry or not raw_name:
            return
        aliases = entry.setdefault(
            "aliases",
            {"artificial_analysis": [], "epoch": [], "arena": [], "vals": []},
        )
        src_list = aliases.setdefault(source_key, [])
        if raw_name not in src_list:
            src_list.append(raw_name)
            self.registry_dirty = True
        lowered = raw_name.strip().lower()
        src_exact = self.exact_lookup.setdefault(source_key, {})
        if lowered not in src_exact:
            src_exact[lowered] = cid
        self._index_canonical_keys(cid, raw_name, str(entry.get("provider") or "Unknown"))

    def merge_and_retire_canonical(self, source_cid: str, target_cid: str) -> None:
        """Transfers aliases and lookup bindings from an untagged temporary entry to its flagship sibling."""
        src_entry = self.canonical_models.get(source_cid)
        tgt_entry = self.canonical_models.get(target_cid)
        if not src_entry or not tgt_entry or source_cid == target_cid:
            return

        for src_key, alias_list in (src_entry.get("aliases") or {}).items():
            for alias in alias_list:
                lowered = alias.strip().lower()
                if self.exact_lookup.get(src_key, {}).get(lowered) == source_cid:
                    self.exact_lookup[src_key][lowered] = target_cid
                self._record_alias(target_cid, src_key, alias)

        for src_dict in self.exact_lookup.values():
            for k, v in list(src_dict.items()):
                if v == source_cid:
                    src_dict[k] = target_cid

        for lookup in (
            self.normalized_lookup,
            self.preview_normalized_lookup,
            self.v1_base_lookup,
            self.preview_v1_base_lookup,
        ):
            for k, v in list(lookup.items()):
                if v == source_cid:
                    lookup[k] = target_cid

        if src_entry.get("is_open_weights") and not tgt_entry.get("is_open_weights"):
            tgt_entry["is_open_weights"] = True
            if src_entry.get("license") and src_entry["license"] != "Proprietary":
                tgt_entry["license"] = src_entry["license"]

        self.canonical_models.pop(source_cid, None)
        self.auto_promoted_ids.discard(source_cid)
        self.registry_dirty = True

    def _infer_release_date(
        self,
        auto_cid: str,
        raw_name: str,
        provider: str = "",
        default_date: str | None = None,
    ) -> str:
        return str(
            _infer_family_metadata(
                self.canonical_models,
                auto_cid,
                raw_name,
                provider=provider,
                default_date=default_date,
            )["release_date"]
        )

    def resolve(
        self,
        source_key: str,
        raw_name: str,
        provider: str = "Unknown",
        auto_promote: bool = False,
        default_release_date: str | None = None,
    ) -> tuple[str, str, dict[str, Any]]:
        """Returns (canonical_id, match_tier, metadata_dict)."""
        lowered = raw_name.strip().lower()

        # Tier 1: Exact Alias Dictionary Lookup
        if lowered in self.exact_lookup.get(source_key, {}):
            cid = self.exact_lookup[source_key][lowered]
            return cid, "tier1_exact", self.canonical_models[cid]

        # Tier 2: Deterministic Slug & Regex Token Normalization
        raw_is_preview = _is_preview_text(raw_name)
        norm_slug = normalize_slug(raw_name)
        matched_cid: str | None = None
        if raw_is_preview and norm_slug in self.preview_normalized_lookup:
            matched_cid = self.preview_normalized_lookup[norm_slug]
        elif norm_slug in self.normalized_lookup:
            matched_cid = self.normalized_lookup[norm_slug]
        if matched_cid is not None and _has_conflicting_checkpoint(raw_name, matched_cid):
            matched_cid = None

        if matched_cid is not None:
            if auto_promote or matched_cid in self.auto_promoted_ids:
                self._record_alias(matched_cid, source_key, raw_name)
            return matched_cid, "tier2_normalized", self.canonical_models[matched_cid]

        inferred_provider = _infer_provider(raw_name, provider)

        # Tier 2b: Provider-stripped + optional standalone v1.0 equivalence (e.g. "Amazon Ergo" <-> "Ergo 1.0")
        if inferred_provider != "Unknown":
            v1_key = (inferred_provider, _v1_base_slug(raw_name, inferred_provider))
            v1_cid: str | None = None
            if raw_is_preview and v1_key in self.preview_v1_base_lookup:
                v1_cid = self.preview_v1_base_lookup[v1_key]
            elif v1_key in self.v1_base_lookup:
                v1_cid = self.v1_base_lookup[v1_key]
            if v1_cid is not None and _has_conflicting_checkpoint(raw_name, v1_cid):
                v1_cid = None
            if v1_cid is not None:
                if auto_promote or v1_cid in self.auto_promoted_ids:
                    self._record_alias(v1_cid, source_key, raw_name)
                return v1_cid, "tier2_normalized", self.canonical_models[v1_cid]

        # Tier 3: Fuzzy Similarity Candidate Search (guarded by numeric version, effort, & preview scope)
        norm_sig = _slug_signature(norm_slug)
        best_cid = None
        best_ratio = 0.0
        fuzzy_pools = (
            (self.preview_normalized_lookup, self.normalized_lookup)
            if raw_is_preview
            else (self.normalized_lookup,)
        )
        for pool in fuzzy_pools:
            pool_best_cid = None
            pool_best_ratio = 0.0
            for cand_slug, cid in pool.items():
                if _has_conflicting_checkpoint(raw_name, cid):
                    continue
                if _slug_signature(cand_slug) != norm_sig:
                    continue
                ratio = difflib.SequenceMatcher(None, norm_slug, cand_slug).ratio()
                if ratio > pool_best_ratio:
                    pool_best_ratio = ratio
                    pool_best_cid = cid
            if pool_best_ratio > best_ratio:
                best_ratio = pool_best_ratio
                best_cid = pool_best_cid
            if pool_best_cid and pool_best_ratio >= 0.92:
                break

        if best_cid and best_ratio >= 0.92:
            if auto_promote or best_cid in self.auto_promoted_ids:
                self._record_alias(best_cid, source_key, raw_name)
            return best_cid, "tier2_fuzzy_high_confidence", self.canonical_models[best_cid]

        effort, reasoning_mode = _infer_effort_and_mode(raw_name)
        clean_display = format_display_name(raw_name, inferred_provider)

        if auto_promote and not is_stealth_model(inferred_provider, raw_name):
            effective_provider = inferred_provider
            prov_slug = canonical_provider_prefix(effective_provider)
            auto_cid = norm_slug if norm_slug.startswith(prov_slug) else f"{prov_slug}-{norm_slug}"
            if auto_cid in self.canonical_models:
                self._record_alias(auto_cid, source_key, raw_name)
                return auto_cid, "tier2_normalized", self.canonical_models[auto_cid]
            inferred_meta = _infer_family_metadata(
                self.canonical_models,
                auto_cid,
                raw_name,
                provider=effective_provider,
                default_date=default_release_date,
            )
            auto_meta: dict[str, Any] = {
                "canonical_id": auto_cid,
                "display_name": clean_display,
                "provider": effective_provider,
                "release_date": inferred_meta["release_date"],
                "license": inferred_meta["license"],
                "is_open_weights": inferred_meta["is_open_weights"],
                "context_window": inferred_meta["context_window"],
                "reasoning_mode": reasoning_mode,
                "thinking_effort": effort,
                "auto_promoted": True,
                "metadata_verified": inferred_meta["metadata_verified"],
                "aliases": {
                    "artificial_analysis": [],
                    "epoch": [],
                    "arena": [],
                    "vals": [],
                },
            }
            auto_meta["aliases"].setdefault(source_key, []).append(raw_name)
            self.canonical_models[auto_cid] = auto_meta
            self.auto_promoted_ids.add(auto_cid)
            self.registry_dirty = True
            self._index_canonical_keys(auto_cid, raw_name, effective_provider)
            self._index_canonical_keys(auto_cid, auto_cid, effective_provider)
            self.exact_lookup.setdefault(source_key, {})[lowered] = auto_cid
            return auto_cid, "tier2_auto_promoted", auto_meta

        provisional_id = f"unmatched-{norm_slug}"
        quarantine_entry = {
            "provisional_id": provisional_id,
            "source_key": source_key,
            "raw_name": raw_name,
            "provider": inferred_provider,
            "normalized_slug": norm_slug,
            "closest_canonical_candidate": best_cid,
            "similarity_score": round(best_ratio, 3),
        }
        self.unmatched_queue.append(quarantine_entry)

        provisional_meta = {
            "canonical_id": provisional_id,
            "display_name": clean_display,
            "provider": inferred_provider,
            "release_date": default_release_date or datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "license": "Proprietary",
            "is_open_weights": False,
            "context_window": 128000,
            "reasoning_mode": reasoning_mode,
            "thinking_effort": effort,
        }
        return provisional_id, "tier3_quarantine", provisional_meta

    def apply_metadata_update(
        self,
        cid: str,
        *,
        release_date: str | None = None,
        open_weights: bool | None = None,
        license_name: str | None = None,
        context_window: int | None = None,
        display_name: str | None = None,
        metadata_verified: bool = False,
    ) -> dict[str, Any] | None:
        """Upgrades metadata on auto-promoted models cleanly without mutating curated entries."""
        entry = self.canonical_models.get(cid)
        if not entry:
            return None
        is_auto = bool(entry.get("auto_promoted") or cid in self.auto_promoted_ids)
        if not is_auto:
            return entry

        cur_prov = str(entry.get("provider") or "Unknown")
        clean_prov = _infer_provider(str(entry.get("display_name") or display_name or cid), cur_prov)
        if clean_prov != "Unknown" and clean_prov != cur_prov:
            entry["provider"] = clean_prov
            self.registry_dirty = True

        if release_date and (not entry.get("metadata_verified") or not entry.get("release_date")):
            if entry.get("release_date") != release_date:
                entry["release_date"] = release_date
                self.registry_dirty = True
            if metadata_verified and not entry.get("metadata_verified"):
                entry["metadata_verified"] = True
                self.registry_dirty = True
        elif metadata_verified and not entry.get("metadata_verified"):
            entry["metadata_verified"] = True
            self.registry_dirty = True

        if open_weights is True and not entry.get("is_open_weights"):
            entry["is_open_weights"] = True
            self.registry_dirty = True

        if license_name and license_name.strip().lower() not in ("proprietary", "commercial"):
            clean_lic = license_name.strip()
            if entry.get("license") != clean_lic and entry.get("license") in (None, "", "Proprietary", "Commercial", "other"):
                entry["license"] = clean_lic
                entry["is_open_weights"] = True
                self.registry_dirty = True

        if context_window and int(context_window) > 128000:
            cur_ctx = int(entry.get("context_window") or 128000)
            new_ctx = int(context_window)
            if cur_ctx == 128000 or new_ctx > cur_ctx:
                entry["context_window"] = new_ctx
                self.registry_dirty = True

        if display_name:
            prov_str = str(entry.get("provider", ""))
            formatted = format_display_name(display_name, prov_str)
            cur_disp = str(entry.get("display_name") or "")
            if formatted and cur_disp != formatted:
                default_slug_disp = format_display_name(cid, prov_str)
                is_default_alias_disp = any(
                    cur_disp == format_display_name(a, prov_str)
                    for al in (entry.get("aliases") or {}).values()
                    for a in al
                )
                # Only upgrade raw lowercase slugs, default slug-derived names, or exact case-folded improvements; never clobber human names
                if (
                    (cur_disp == cur_disp.lower() and formatted != formatted.lower())
                    or cur_disp == formatted.lower()
                    or cur_disp == default_slug_disp
                    or is_default_alias_disp
                ):
                    entry["display_name"] = formatted
                    self.registry_dirty = True

        return entry

    def save_registry(self, path: Path | None = None) -> bool:
        """Persists newly auto-promoted canonical models and alias updates back to model_aliases.json."""
        if not self.auto_promoted_ids and not self.registry_dirty:
            return False
        target = path or self.aliases_path
        payload = {
            "registry_version": self.registry_version,
            "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "models": list(self.canonical_models.values()),
        }
        target.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        return True

    def save_unmatched_queue(self, path: Path | None = None) -> Path:
        target = path or UNMATCHED_PATH
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "unmatched_count": len(self.unmatched_queue),
            "unmatched_models": self.unmatched_queue,
        }
        target.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        return target
