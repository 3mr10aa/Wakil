"""Provider layer for hosted fallback (v1.0.7).

The phone must keep answering when the local agent is unreachable. This module
is the server's half of that: it ships the provider catalogue we already built
and the routing policy the client mirrors, so both sides route the same way and
the app never invents a provider, a base URL or an order.

Sources, stated because the design is built on them and not on memory:

* ``agent/catalog/providers.json`` — "providers.merged.json", built
  2026-12-17 (Drive id 1SmniXD5Je81NnAJME1nPRwn-AQerJdtR): 446 providers, 54
  usable today with a verified key page, 37 with an ``api_base``, 7,440 models
  attributed from litellm, per-row evidence and verification tiers.
* Routing policy: the rules Amr set in his own design log (Drive id
  1CEPJi9ze00nU1vCs6LbxxcbJO5ox6Soa, 2026-12-20) — local first, hosted as
  fallback, a written routing rule with its reason visible, and the default
  chain "local -> keyless chain -> 503 no_verified_key".
* Failover vocabulary: the ten-gateway study (Drive id
  1w3tDHAXE63zkRqt0JDuanLZdQ_APgo1_, 2026-12-09) — cooldown keyed by
  (provider, model, key) honouring the provider's own Retry-After, one attempt
  row per upstream attempt, and no silent plaintext or silent degradation.

No key material lives here, and this module never calls a provider.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

_CATALOG_PATH = Path(__file__).with_name("catalog") / "providers.json"
_LOCK = threading.Lock()
_CACHE: dict | None = None

# Deterministic order first, health-aware second (gateway study, Tier 3 §12).
POLICY = {
    "order": ["local_agent", "hosted"],
    "local_first": True,
    "failover_on": ["connection_error", "timeout", "http_429", "http_5xx",
                    "empty_response", "auth_error"],
    "no_failover_on": ["http_413", "http_415", "user_cancel"],
    # A 400 is normally the request's fault, but some providers answer a bad
    # key with 400 (Google API_KEY_INVALID, xAI "Incorrect API key"), so the
    # body decides: named-key 400 = auth failure and it DOES fail over.
    "http_400_rule": "auth_failure_when_body_names_the_key",
    "cooldown": {
        "scope": "provider+model+key",
        "base_seconds": 2,
        "max_seconds": 120,
        "honour_retry_after": True,
    },
    "timeouts_seconds": {"local_agent_probe": 2, "hosted_request": 60,
                         "stream_idle": 20},
    "local_retry_after_seconds": 30,
    "max_attempts_per_turn": 3,
    "final_error": "no_verified_key",
    "attempt_log": ["provider", "model", "key_id", "status", "latency_ms",
                    "which_attempt_answered"],
}


def _load() -> dict:
    global _CACHE
    with _LOCK:
        if _CACHE is None:
            try:
                _CACHE = json.loads(_CATALOG_PATH.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                _CACHE = {"providers": [], "counts": {}, "rules": {}}
        return _CACHE


def _row_public(p: dict) -> dict:
    """One provider, with the fields a router needs and nothing secret."""
    key_link = p.get("key_link") or {}
    return {
        "id": p.get("id"),
        "name": p.get("display_name"),
        "api_base": p.get("api_base"),
        "openai_compatible": p.get("openai_compatible"),
        "auth": p.get("auth"),
        "models_count": p.get("models_count"),
        "median_context_tokens": p.get("median_context_tokens"),
        "verified_key_page": bool(p.get("has_verified_key_page")),
        "usable_today": bool(p.get("usable_today")),
        "verification_tier": p.get("verification_tier"),
        "key_page": key_link.get("url") if isinstance(key_link, dict) else None,
        "docs": p.get("doc_url"),
    }


def routable() -> list[dict]:
    """Providers a router can actually reach: verified, usable, with a base."""
    return [_row_public(p) for p in _load().get("providers", [])
            if p.get("usable_today") and p.get("api_base")]


def not_routable_reason(p: dict) -> str:
    return str(p.get("not_usable_reason") or
               ("no api_base" if not p.get("api_base") else ""))


def meta() -> dict:
    data = _load()
    return {
        "file": data.get("file"),
        "built": data.get("built"),
        "models_source": data.get("read_date_litellm"),
        "counts": data.get("counts") or {},
        "rules": data.get("rules") or {},
    }


def view(full: bool = False) -> dict:
    """The endpoint payload: policy + routable providers, never any key."""
    data = _load()
    out = {
        "version": 1,
        "catalog": meta(),
        "policy": POLICY,
        "keys": {
            "where": "device",
            "store": "encrypted-local",
            "note": "المفاتيح متخزنة مشفّرة على الجهاز جوّه مجلد البرنامج "
                    "(agent/keystore.py)، ومفيش أي نقطة بترجّع المفتاح نفسه — "
                    "المقنّع بس",
        },
        "providers": routable(),
        "counts": {
            "all": len(data.get("providers", [])),
            "routable": len(routable()),
        },
    }
    if full:
        out["all_providers"] = [_row_public(p) for p in data.get("providers", [])]
    return out
