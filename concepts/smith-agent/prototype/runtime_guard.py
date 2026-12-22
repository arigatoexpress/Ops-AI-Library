"""Fail-closed Smith Agent runtime guard, cascade router, and SHA-256 receipt verifier.

Implements the synthetic proof-of-concept controls described in:
- concepts/smith-agent.md (agency ladder 0..4, retry ceiling escalation, Auditor proof gate)
- concepts/integrated-operations-architecture.md (v1.0 shared event envelope validation)

Public prototype only: offline standard-library Python, synthetic inputs only,
and human review required on every allowed draft. Unkeyed SHA-256 digests act as
deterministic reproducibility checksums; pass an out-of-repo hmac_key when
cryptographic origin authentication is required.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum, IntEnum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

UTC_ISO_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
SYNTHETIC_EMAIL = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.invalid$", re.IGNORECASE)
TRACKING_CONTIGUOUS = re.compile(r"(?<!\d)\d{12,22}(?!\d)")
TRACKING_SEPARATED = re.compile(r"(?<!\d)(?:\d[ -]?){12,22}(?!\d)")
URL_TOKEN_CANDIDATE = re.compile(r"(?:[A-Za-z][A-Za-z0-9+.-]*://|//)[^\s\"'<>]+")
LOCAL_PATH_CANDIDATE = re.compile(
    r"(?:^|[\s\"'=])(?:[A-Za-z]:[\\/]|\\\\[A-Za-z0-9._-]+\\|/(?:Users|home|private|var|etc)/)",
    re.IGNORECASE,
)
SHA256_HEX_PATTERN = re.compile(r"^[0-9a-f]{64}$")

ENVELOPE_TOP_KEYS = frozenset(
    {
        "schema_version",
        "event_id",
        "event_time",
        "source_type",
        "source_id",
        "purpose",
        "data_classification",
        "payload",
        "quality",
        "lineage",
    }
)
QUALITY_KEYS = frozenset({"confidence", "missing_fields", "calibration_version"})
LINEAGE_KEYS = frozenset({"producer_version", "retention_class"})
ATTEMPTED_TIER_KEYS = frozenset({"tier_id", "outcome", "reason"})

RECEIPT_KEYS = frozenset(
    {
        "receipt_version",
        "auth_mode",
        "event_id",
        "envelope_sha256",
        "source_id",
        "sequence",
        "observed_time",
        "expires_at",
        "data_classification",
        "agency_level",
        "guard_state",
        "decision",
        "selected_tier_id",
        "selected_model_id",
        "tokens_reserved",
        "attempted_tiers",
        "degradation_reasons",
        "refusal_reasons",
        "prompt_version",
        "policy_version",
        "producer_version",
        "output_sha256",
        "human_review_required",
        "receipt_sha256",
        "receipt_hmac_sha256",
    }
)


class GuardState(str, Enum):
    """Three-state operational guard. Boolean health flags are prohibited."""

    OK = "OK"
    DEGRADED = "DEGRADED"
    UNKNOWN = "UNKNOWN"


class AgencyLevel(IntEnum):
    """Smith Agent agency ladder (concepts/smith-agent.md)."""

    READ_EXPLAIN = 0
    RECOMMEND = 1
    DRAFT_STAGE = 2
    EXECUTE_REVERSIBLE = 3
    EXECUTE_CONSEQUENTIAL = 4


class AuditDecision(str, Enum):
    """Auditor disposition for a proposed inference step."""

    ALLOW_DRAFT = "ALLOW_DRAFT"
    REFUSE = "REFUSE"
    ESCALATE = "ESCALATE"


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_number(value: Any) -> bool:
    if _is_strict_int(value):
        return True
    return isinstance(value, float) and math.isfinite(value)


def _require_non_empty_str(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip()


def parse_utc_timestamp(raw: Any, field_name: str) -> datetime:
    text = _require_non_empty_str(raw, field_name)
    if not UTC_ISO_PATTERN.fullmatch(text):
        raise ValueError(f"{field_name} must use UTC ISO-8601 format YYYY-MM-DDTHH:MM:SSZ")
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def format_utc_timestamp(moment: datetime) -> str:
    if not isinstance(moment, datetime) or moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("moment must be a timezone-aware datetime")
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_approved_invalid_host(hostname: str | None) -> bool:
    if not hostname:
        return False
    normalized = hostname.rstrip(".").lower()
    if not normalized:
        return False
    try:
        ascii_host = normalized.encode("idna").decode("ascii")
    except UnicodeError:
        return False
    return ascii_host == "invalid" or ascii_host.endswith(".invalid")


def _contains_ip_literal(text: str) -> bool:
    for raw_token in re.split(r"[\s,;()\"'<>]+", text):
        token = raw_token.strip("[]")
        if not token:
            continue
        if ":" in token or token.count(".") == 3:
            candidate = token.split("/", 1)[0]
            try:
                ipaddress.ip_address(candidate)
                return True
            except ValueError:
                pass
    return False


def _scan_public_demo_text(value: str, path: str) -> None:
    if LOCAL_PATH_CANDIDATE.search(value):
        raise ValueError(f"{path} contains a local filesystem path prohibited in public fixtures")

    for url_match in URL_TOKEN_CANDIDATE.findall(value):
        target = f"http:{url_match}" if url_match.startswith("//") else url_match
        parsed = urlsplit(target)
        if parsed.username is not None or parsed.password is not None:
            raise ValueError(f"{path} contains URL userinfo credentials prohibited in public fixtures")
        if not _is_approved_invalid_host(parsed.hostname):
            raise ValueError(f"{path} contains a non-.invalid URL host prohibited in public fixtures")

    for token in re.split(r"[\s,;<>\"'()]+", value):
        if "@" in token:
            cleaned = token.strip(".,;:!?")
            if not SYNTHETIC_EMAIL.fullmatch(cleaned):
                raise ValueError(f"{path} contains a non-.invalid email or @-identifier")

    if _contains_ip_literal(value):
        raise ValueError(f"{path} contains an IPv4 or IPv6 literal prohibited in public fixtures")

    if TRACKING_CONTIGUOUS.search(value):
        raise ValueError(f"{path} contains a tracking-number-shaped token")
    for sep_match in TRACKING_SEPARATED.findall(value):
        digits_only = re.sub(r"\D", "", sep_match)
        if 12 <= len(digits_only) <= 22:
            raise ValueError(f"{path} contains a separated tracking-number-shaped token")


def _scan_public_demo_value(value: Any, path: str) -> None:
    if value is None or isinstance(value, bool):
        return
    if _is_strict_int(value):
        if TRACKING_CONTIGUOUS.fullmatch(str(abs(value))):
            raise ValueError(f"{path} contains a tracking-number-shaped integer")
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{path} contains a non-finite float")
        return
    if isinstance(value, str):
        _scan_public_demo_text(value, path)
        return
    if isinstance(value, Mapping):
        for key, member in value.items():
            key_str = _require_non_empty_str(key, f"{path}.<key>")
            _scan_public_demo_text(key_str, f"{path}.<key>")
            _scan_public_demo_value(member, f"{path}.{key_str}")
        return
    if isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            _scan_public_demo_value(item, f"{path}[{idx}]")
        return
    raise ValueError(f"{path} contains unsupported value type {type(value).__name__}")


def _assert_canonicalizable(value: Any, path: str = "root") -> None:
    if value is None or isinstance(value, (bool, str)) or _is_strict_int(value):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{path} contains non-finite float")
        return
    if isinstance(value, Mapping):
        for key, member in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{path} contains non-string JSON key {type(key).__name__}")
            _assert_canonicalizable(member, f"{path}.{key}")
        return
    if isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            _assert_canonicalizable(item, f"{path}[{idx}]")
        return
    raise ValueError(f"{path} contains non-JSON-canonical type {type(value).__name__}")


def canonical_json_bytes(payload: Mapping[str, Any]) -> bytes:
    if not isinstance(payload, Mapping):
        raise ValueError("payload must be a mapping")
    _assert_canonicalizable(payload)
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def sha256_hex(data: bytes | str) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def hmac_sha256_hex(key: bytes, data: bytes) -> str:
    if not isinstance(key, (bytes, bytearray)) or len(key) < 16:
        raise ValueError("hmac_key must be bytes of length >= 16")
    return hmac.new(bytes(key), data, hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class EventEnvelope:
    schema_version: str
    event_id: str
    event_time: str
    source_type: str
    source_id: str
    purpose: str
    data_classification: str
    payload: dict[str, Any]
    confidence: float
    missing_fields: tuple[str, ...]
    calibration_version: str
    producer_version: str
    retention_class: str
    max_age_seconds: int = 900
    max_future_skew_seconds: int = 30

    def canonical_sha256(self) -> str:
        body: dict[str, Any] = {
            "schema_version": self.schema_version,
            "event_id": self.event_id,
            "event_time": self.event_time,
            "source_type": self.source_type,
            "source_id": self.source_id,
            "purpose": self.purpose,
            "data_classification": self.data_classification,
            "payload": self.payload,
            "quality": {
                "confidence": self.confidence,
                "missing_fields": list(self.missing_fields),
                "calibration_version": self.calibration_version,
            },
            "lineage": {
                "producer_version": self.producer_version,
                "retention_class": self.retention_class,
            },
        }
        return sha256_hex(canonical_json_bytes(body))


@dataclass(frozen=True)
class InferenceTier:
    tier_id: str
    model_id: str
    health_state: GuardState
    context_window_tokens: int
    consecutive_failures: int = 0
    failure_threshold: int = 3
    cooldown_until: str | None = None
    heartbeat_time: str | None = None
    max_heartbeat_age_seconds: int = 120
    allow_degraded: bool = False

    def __post_init__(self) -> None:
        clean_tier = _require_non_empty_str(self.tier_id, "tier_id")
        clean_model = _require_non_empty_str(self.model_id, "model_id")
        _scan_public_demo_text(clean_tier, "tier_id")
        _scan_public_demo_text(clean_model, "model_id")
        if isinstance(self.health_state, bool) or not isinstance(self.health_state, GuardState):
            raise ValueError("health_state must be an explicit GuardState enum (boolean guards are prohibited)")
        if not _is_strict_int(self.context_window_tokens) or self.context_window_tokens <= 0:
            raise ValueError("context_window_tokens must be a positive integer")
        if not _is_strict_int(self.consecutive_failures) or self.consecutive_failures < 0:
            raise ValueError("consecutive_failures must be a non-negative integer")
        if not _is_strict_int(self.failure_threshold) or self.failure_threshold <= 0:
            raise ValueError("failure_threshold must be a positive integer")
        if not _is_strict_int(self.max_heartbeat_age_seconds) or self.max_heartbeat_age_seconds <= 0:
            raise ValueError("max_heartbeat_age_seconds must be a positive integer")
        if not isinstance(self.allow_degraded, bool):
            raise ValueError("allow_degraded must be a bool")
        if self.cooldown_until is not None:
            parse_utc_timestamp(self.cooldown_until, "cooldown_until")
        if self.heartbeat_time is not None:
            parse_utc_timestamp(self.heartbeat_time, "heartbeat_time")


@dataclass(frozen=True)
class TokenBudget:
    remaining_tokens: int
    estimated_input_tokens: int
    max_output_tokens: int
    attempt: int = 1
    max_attempts: int = 3

    def __post_init__(self) -> None:
        if not _is_strict_int(self.remaining_tokens) or self.remaining_tokens < 0:
            raise ValueError("remaining_tokens must be a non-negative integer")
        if not _is_strict_int(self.estimated_input_tokens) or self.estimated_input_tokens <= 0:
            raise ValueError("estimated_input_tokens must be a positive integer")
        if not _is_strict_int(self.max_output_tokens) or self.max_output_tokens <= 0:
            raise ValueError("max_output_tokens must be a positive integer")
        if not _is_strict_int(self.attempt) or self.attempt < 1:
            raise ValueError("attempt must be an integer >= 1")
        if not _is_strict_int(self.max_attempts) or self.max_attempts < 1:
            raise ValueError("max_attempts must be an integer >= 1")


@dataclass(frozen=True)
class CascadeRouteResult:
    decision: AuditDecision
    guard_state: GuardState
    selected_tier_id: str | None
    selected_model_id: str | None
    tokens_reserved: int
    attempted_tiers: tuple[dict[str, str], ...]
    degradation_reasons: tuple[str, ...]
    refusal_reasons: tuple[str, ...]
    event_id: str = ""
    envelope_sha256: str = ""
    agency_level: AgencyLevel = AgencyLevel.DRAFT_STAGE
    routed_at: str = ""


def _check_freshness(
    event_dt: datetime,
    ref_dt: datetime,
    *,
    max_age_seconds: int,
    max_future_skew_seconds: int,
) -> None:
    age_seconds = (ref_dt - event_dt).total_seconds()
    if age_seconds > max_age_seconds:
        raise ValueError(f"Envelope event_time is stale ({age_seconds:.0f}s > {max_age_seconds}s)")
    if -age_seconds > max_future_skew_seconds:
        raise ValueError(
            f"Envelope event_time is in the future ({-age_seconds:.0f}s > {max_future_skew_seconds}s)"
        )


def validate_event_envelope(
    raw: Mapping[str, Any],
    *,
    reference_time: str,
    max_age_seconds: int = 900,
    max_future_skew_seconds: int = 30,
) -> EventEnvelope:
    if not isinstance(raw, Mapping):
        raise ValueError("Envelope must be a mapping")
    if not _is_strict_int(max_age_seconds) or max_age_seconds <= 0:
        raise ValueError("max_age_seconds must be a positive integer")
    if not _is_strict_int(max_future_skew_seconds) or max_future_skew_seconds < 0:
        raise ValueError("max_future_skew_seconds must be a non-negative integer")

    keys = set(raw.keys())
    missing = ENVELOPE_TOP_KEYS - keys
    if missing:
        raise ValueError(f"Missing required envelope fields: {', '.join(sorted(missing))}")
    extra = keys - ENVELOPE_TOP_KEYS
    if extra:
        raise ValueError(f"Unexpected envelope fields: {', '.join(sorted(extra))}")

    schema_version = _require_non_empty_str(raw["schema_version"], "schema_version")
    if schema_version != "1.0":
        raise ValueError("schema_version must be '1.0'")

    data_classification = _require_non_empty_str(raw["data_classification"], "data_classification")
    if data_classification != "synthetic":
        raise ValueError("Public prototype requires data_classification == 'synthetic'")

    ref_dt = parse_utc_timestamp(reference_time, "reference_time")
    event_time = _require_non_empty_str(raw["event_time"], "event_time")
    event_dt = parse_utc_timestamp(event_time, "event_time")
    _check_freshness(
        event_dt,
        ref_dt,
        max_age_seconds=max_age_seconds,
        max_future_skew_seconds=max_future_skew_seconds,
    )

    event_id = _require_non_empty_str(raw["event_id"], "event_id")
    source_type = _require_non_empty_str(raw["source_type"], "source_type")
    source_id = _require_non_empty_str(raw["source_id"], "source_id")
    purpose = _require_non_empty_str(raw["purpose"], "purpose")

    payload_raw = raw["payload"]
    if not isinstance(payload_raw, Mapping):
        raise ValueError("payload must be a JSON object")
    _scan_public_demo_value(payload_raw, "payload")
    _assert_canonicalizable(payload_raw, "payload")
    payload_copy: dict[str, Any] = json.loads(canonical_json_bytes(payload_raw).decode("utf-8"))

    quality_raw = raw["quality"]
    if not isinstance(quality_raw, Mapping) or set(quality_raw.keys()) != QUALITY_KEYS:
        raise ValueError("quality must contain exactly confidence, missing_fields, calibration_version")
    conf_raw = quality_raw["confidence"]
    if not _is_finite_number(conf_raw):
        raise ValueError("quality.confidence must be a finite number (booleans prohibited)")
    if _is_strict_int(conf_raw) and conf_raw not in (0, 1):
        raise ValueError("quality.confidence must be between 0.0 and 1.0")
    confidence = float(conf_raw)
    if not 0.0 <= confidence <= 1.0:
        raise ValueError("quality.confidence must be between 0.0 and 1.0")

    missing_raw = quality_raw["missing_fields"]
    if not isinstance(missing_raw, list) or not all(
        isinstance(item, str) and item.strip() for item in missing_raw
    ):
        raise ValueError("quality.missing_fields must be a list of non-empty field names")
    missing_fields = tuple(item.strip() for item in missing_raw)
    for idx, mf in enumerate(missing_fields):
        _scan_public_demo_text(mf, f"quality.missing_fields[{idx}]")
    calibration_version = _require_non_empty_str(
        quality_raw["calibration_version"], "quality.calibration_version"
    )

    lineage_raw = raw["lineage"]
    if not isinstance(lineage_raw, Mapping) or set(lineage_raw.keys()) != LINEAGE_KEYS:
        raise ValueError("lineage must contain exactly producer_version and retention_class")
    producer_version = _require_non_empty_str(
        lineage_raw["producer_version"], "lineage.producer_version"
    )
    retention_class = _require_non_empty_str(
        lineage_raw["retention_class"], "lineage.retention_class"
    )

    for label, field_val in (
        ("event_id", event_id),
        ("source_type", source_type),
        ("source_id", source_id),
        ("purpose", purpose),
        ("calibration_version", calibration_version),
        ("producer_version", producer_version),
        ("retention_class", retention_class),
    ):
        _scan_public_demo_text(field_val, label)

    return EventEnvelope(
        schema_version=schema_version,
        event_id=event_id,
        event_time=event_time,
        source_type=source_type,
        source_id=source_id,
        purpose=purpose,
        data_classification=data_classification,
        payload=payload_copy,
        confidence=confidence,
        missing_fields=missing_fields,
        calibration_version=calibration_version,
        producer_version=producer_version,
        retention_class=retention_class,
        max_age_seconds=max_age_seconds,
        max_future_skew_seconds=max_future_skew_seconds,
    )


def route_inference_cascade(
    *,
    envelope: EventEnvelope,
    tiers: Sequence[InferenceTier],
    budget: TokenBudget,
    agency_level: AgencyLevel,
    reference_time: str,
) -> CascadeRouteResult:
    if not isinstance(envelope, EventEnvelope):
        raise ValueError("envelope must be a validated EventEnvelope")
    if not isinstance(budget, TokenBudget):
        raise ValueError("budget must be a TokenBudget")
    if isinstance(agency_level, bool) or not isinstance(agency_level, AgencyLevel):
        raise ValueError("agency_level must be an AgencyLevel enum")
    if not tiers:
        raise ValueError("tiers must contain at least one InferenceTier")
    seen_tier_ids: set[str] = set()
    for tier in tiers:
        if not isinstance(tier, InferenceTier):
            raise ValueError("Every tier must be an InferenceTier instance")
        if tier.tier_id in seen_tier_ids:
            raise ValueError(f"Duplicate tier_id '{tier.tier_id}' in cascade configuration")
        seen_tier_ids.add(tier.tier_id)

    ref_dt = parse_utc_timestamp(reference_time, "reference_time")
    normalized_ref = format_utc_timestamp(ref_dt)
    event_dt = parse_utc_timestamp(envelope.event_time, "envelope.event_time")
    _check_freshness(
        event_dt,
        ref_dt,
        max_age_seconds=envelope.max_age_seconds,
        max_future_skew_seconds=envelope.max_future_skew_seconds,
    )
    env_sha = envelope.canonical_sha256()

    if agency_level >= AgencyLevel.EXECUTE_REVERSIBLE:
        return CascadeRouteResult(
            decision=AuditDecision.REFUSE,
            guard_state=GuardState.UNKNOWN,
            selected_tier_id=None,
            selected_model_id=None,
            tokens_reserved=0,
            attempted_tiers=(),
            degradation_reasons=(),
            refusal_reasons=("agency_level_exceeds_public_prototype_ceiling",),
            event_id=envelope.event_id,
            envelope_sha256=env_sha,
            agency_level=agency_level,
            routed_at=normalized_ref,
        )

    if envelope.missing_fields:
        return CascadeRouteResult(
            decision=AuditDecision.REFUSE,
            guard_state=GuardState.UNKNOWN,
            selected_tier_id=None,
            selected_model_id=None,
            tokens_reserved=0,
            attempted_tiers=(),
            degradation_reasons=(),
            refusal_reasons=("envelope_missing_required_evidence_fields",),
            event_id=envelope.event_id,
            envelope_sha256=env_sha,
            agency_level=agency_level,
            routed_at=normalized_ref,
        )

    if budget.attempt > budget.max_attempts:
        return CascadeRouteResult(
            decision=AuditDecision.ESCALATE,
            guard_state=GuardState.DEGRADED,
            selected_tier_id=None,
            selected_model_id=None,
            tokens_reserved=0,
            attempted_tiers=(),
            degradation_reasons=(),
            refusal_reasons=("retry_ceiling_exhausted_escalate_to_human",),
            event_id=envelope.event_id,
            envelope_sha256=env_sha,
            agency_level=agency_level,
            routed_at=normalized_ref,
        )

    required_tokens = budget.estimated_input_tokens + budget.max_output_tokens
    if required_tokens > budget.remaining_tokens:
        return CascadeRouteResult(
            decision=AuditDecision.ESCALATE,
            guard_state=GuardState.DEGRADED,
            selected_tier_id=None,
            selected_model_id=None,
            tokens_reserved=0,
            attempted_tiers=(),
            degradation_reasons=(),
            refusal_reasons=("token_budget_exhausted",),
            event_id=envelope.event_id,
            envelope_sha256=env_sha,
            agency_level=agency_level,
            routed_at=normalized_ref,
        )

    attempted: list[dict[str, str]] = []
    prior_skip_reasons: list[str] = []
    unknown_count = 0

    for idx, tier in enumerate(tiers):
        if tier.health_state == GuardState.UNKNOWN:
            unknown_count += 1
            reason = "tier_health_unknown"
            attempted.append({"tier_id": tier.tier_id, "outcome": "skipped", "reason": reason})
            prior_skip_reasons.append(f"fallback_from_{tier.tier_id}:{reason}")
            continue

        if tier.heartbeat_time is None:
            unknown_count += 1
            reason = "heartbeat_missing"
            attempted.append({"tier_id": tier.tier_id, "outcome": "skipped", "reason": reason})
            prior_skip_reasons.append(f"fallback_from_{tier.tier_id}:{reason}")
            continue

        hb_dt = parse_utc_timestamp(tier.heartbeat_time, "heartbeat_time")
        hb_age = (ref_dt - hb_dt).total_seconds()
        if hb_age > tier.max_heartbeat_age_seconds or hb_age < -30:
            unknown_count += 1
            reason = "heartbeat_stale_or_future_skewed"
            attempted.append({"tier_id": tier.tier_id, "outcome": "skipped", "reason": reason})
            prior_skip_reasons.append(f"fallback_from_{tier.tier_id}:{reason}")
            continue

        half_open_probe = False
        if tier.consecutive_failures >= tier.failure_threshold:
            if tier.cooldown_until is None:
                reason = "circuit_breaker_open"
                attempted.append({"tier_id": tier.tier_id, "outcome": "skipped", "reason": reason})
                prior_skip_reasons.append(f"fallback_from_{tier.tier_id}:{reason}")
                continue
            cooldown_dt = parse_utc_timestamp(tier.cooldown_until, "cooldown_until")
            if ref_dt < cooldown_dt:
                reason = "circuit_breaker_open"
                attempted.append({"tier_id": tier.tier_id, "outcome": "skipped", "reason": reason})
                prior_skip_reasons.append(f"fallback_from_{tier.tier_id}:{reason}")
                continue
            half_open_probe = True

        if required_tokens > tier.context_window_tokens:
            reason = "context_window_exceeded"
            attempted.append({"tier_id": tier.tier_id, "outcome": "skipped", "reason": reason})
            prior_skip_reasons.append(f"fallback_from_{tier.tier_id}:{reason}")
            continue

        if tier.health_state == GuardState.DEGRADED and not tier.allow_degraded:
            reason = "degraded_tier_not_permitted"
            attempted.append({"tier_id": tier.tier_id, "outcome": "skipped", "reason": reason})
            prior_skip_reasons.append(f"fallback_from_{tier.tier_id}:{reason}")
            continue

        degradation: list[str] = list(prior_skip_reasons)
        if tier.health_state == GuardState.DEGRADED:
            degradation.append(f"selected_tier_degraded:{tier.tier_id}")
        if half_open_probe:
            degradation.append("half_open_circuit_probe")

        guard_state = GuardState.OK if (idx == 0 and not degradation) else GuardState.DEGRADED
        attempted.append({"tier_id": tier.tier_id, "outcome": "selected", "reason": guard_state.value})
        return CascadeRouteResult(
            decision=AuditDecision.ALLOW_DRAFT,
            guard_state=guard_state,
            selected_tier_id=tier.tier_id,
            selected_model_id=tier.model_id,
            tokens_reserved=required_tokens,
            attempted_tiers=tuple(attempted),
            degradation_reasons=tuple(degradation),
            refusal_reasons=(),
            event_id=envelope.event_id,
            envelope_sha256=env_sha,
            agency_level=agency_level,
            routed_at=normalized_ref,
        )

    if unknown_count == len(tiers):
        return CascadeRouteResult(
            decision=AuditDecision.REFUSE,
            guard_state=GuardState.UNKNOWN,
            selected_tier_id=None,
            selected_model_id=None,
            tokens_reserved=0,
            attempted_tiers=tuple(attempted),
            degradation_reasons=(),
            refusal_reasons=("all_tiers_unavailable_or_unknown",),
            event_id=envelope.event_id,
            envelope_sha256=env_sha,
            agency_level=agency_level,
            routed_at=normalized_ref,
        )

    terminal_state = GuardState.UNKNOWN if unknown_count > 0 else GuardState.DEGRADED
    return CascadeRouteResult(
        decision=AuditDecision.ESCALATE,
        guard_state=terminal_state,
        selected_tier_id=None,
        selected_model_id=None,
        tokens_reserved=0,
        attempted_tiers=tuple(attempted),
        degradation_reasons=tuple(prior_skip_reasons),
        refusal_reasons=("no_tier_satisfied_constraints",),
        event_id=envelope.event_id,
        envelope_sha256=env_sha,
        agency_level=agency_level,
        routed_at=normalized_ref,
    )


def build_execution_receipt(
    *,
    envelope: EventEnvelope,
    route: CascadeRouteResult,
    agency_level: AgencyLevel,
    sequence: int,
    observed_time: str,
    ttl_seconds: int,
    prompt_version: str,
    policy_version: str,
    draft_text: str | None = None,
    hmac_key: bytes | None = None,
) -> dict[str, Any]:
    if not isinstance(envelope, EventEnvelope):
        raise ValueError("envelope must be a validated EventEnvelope")
    if not isinstance(route, CascadeRouteResult):
        raise ValueError("route must be a CascadeRouteResult")
    if isinstance(agency_level, bool) or not isinstance(agency_level, AgencyLevel):
        raise ValueError("agency_level must be an AgencyLevel enum")
    if not _is_strict_int(sequence) or sequence < 1:
        raise ValueError("sequence must be an integer >= 1")
    if not _is_strict_int(ttl_seconds) or not 1 <= ttl_seconds <= 86400:
        raise ValueError("ttl_seconds must be between 1 and 86400")

    obs_dt = parse_utc_timestamp(observed_time, "observed_time")
    normalized_obs = format_utc_timestamp(obs_dt)
    env_sha = envelope.canonical_sha256()

    if (
        route.event_id != envelope.event_id
        or route.envelope_sha256 != env_sha
        or route.agency_level != agency_level
        or route.routed_at != normalized_obs
    ):
        raise ValueError("route context does not match envelope, agency_level, or observed_time")

    expires_at = format_utc_timestamp(obs_dt + timedelta(seconds=ttl_seconds))
    clean_prompt_version = _require_non_empty_str(prompt_version, "prompt_version")
    clean_policy_version = _require_non_empty_str(policy_version, "policy_version")
    _scan_public_demo_text(clean_prompt_version, "prompt_version")
    _scan_public_demo_text(clean_policy_version, "policy_version")

    output_digest: str | None = None
    if route.decision == AuditDecision.ALLOW_DRAFT:
        if not isinstance(draft_text, str) or not draft_text.strip():
            raise ValueError("draft_text is required when decision == ALLOW_DRAFT")
        if "HUMAN REVIEW REQUIRED" not in draft_text:
            raise ValueError("Allowed draft_text must include the 'HUMAN REVIEW REQUIRED' banner")
        _scan_public_demo_text(draft_text, "draft_text")
        output_digest = sha256_hex(draft_text)
    elif draft_text is not None:
        raise ValueError("draft_text must be None when decision is REFUSE or ESCALATE")

    auth_mode = "hmac-sha256" if hmac_key is not None else "unkeyed-sha256-checksum"
    unsigned_body: dict[str, Any] = {
        "receipt_version": "1.0",
        "auth_mode": auth_mode,
        "event_id": envelope.event_id,
        "envelope_sha256": env_sha,
        "source_id": envelope.source_id,
        "sequence": sequence,
        "observed_time": normalized_obs,
        "expires_at": expires_at,
        "data_classification": envelope.data_classification,
        "agency_level": int(agency_level),
        "guard_state": route.guard_state.value,
        "decision": route.decision.value,
        "selected_tier_id": route.selected_tier_id,
        "selected_model_id": route.selected_model_id,
        "tokens_reserved": route.tokens_reserved,
        "attempted_tiers": [dict(item) for item in route.attempted_tiers],
        "degradation_reasons": list(route.degradation_reasons),
        "refusal_reasons": list(route.refusal_reasons),
        "prompt_version": clean_prompt_version,
        "policy_version": clean_policy_version,
        "producer_version": envelope.producer_version,
        "output_sha256": output_digest,
        "human_review_required": True,
    }
    canonical_bytes = canonical_json_bytes(unsigned_body)
    digest = sha256_hex(canonical_bytes)
    mac_digest = hmac_sha256_hex(hmac_key, canonical_bytes) if hmac_key is not None else None

    signed = dict(unsigned_body)
    signed["receipt_sha256"] = digest
    signed["receipt_hmac_sha256"] = mac_digest
    return signed


def _validate_string_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) and bool(item.strip()) for item in value)


def _validate_attempted_tiers(value: Any) -> bool:
    if not isinstance(value, list):
        return False
    for entry in value:
        if not isinstance(entry, Mapping) or set(entry.keys()) != ATTEMPTED_TIER_KEYS:
            return False
        if not all(isinstance(entry[k], str) and bool(entry[k].strip()) for k in ATTEMPTED_TIER_KEYS):
            return False
        if entry["outcome"] not in {"skipped", "selected"}:
            return False
    return True


def verify_execution_receipt(
    receipt: Mapping[str, Any],
    *,
    current_time: str,
    expected_draft_text: str | None = None,
    hmac_key: bytes | None = None,
) -> tuple[bool, tuple[str, ...]]:
    reasons: list[str] = []
    if not isinstance(receipt, Mapping):
        return False, ("receipt_not_a_mapping",)

    keys = set(receipt.keys())
    if keys != RECEIPT_KEYS:
        return False, ("receipt_schema_keys_mismatch",)

    try:
        now_dt = parse_utc_timestamp(current_time, "current_time")
        obs_dt = parse_utc_timestamp(receipt["observed_time"], "observed_time")
        exp_dt = parse_utc_timestamp(receipt["expires_at"], "expires_at")
    except ValueError:
        return False, ("invalid_timestamp_format",)

    if receipt["receipt_version"] != "1.0":
        reasons.append("unsupported_receipt_version")
    if receipt["auth_mode"] not in {"unkeyed-sha256-checksum", "hmac-sha256"}:
        reasons.append("invalid_auth_mode")
    if receipt["data_classification"] != "synthetic":
        reasons.append("non_synthetic_data_classification")
    if receipt["human_review_required"] is not True:
        reasons.append("human_review_flag_missing")
    if not _is_strict_int(receipt["sequence"]) or receipt["sequence"] < 1:
        reasons.append("invalid_sequence")

    for str_field in ("event_id", "source_id", "prompt_version", "policy_version", "producer_version"):
        val = receipt[str_field]
        if not isinstance(val, str) or not val.strip():
            reasons.append(f"invalid_{str_field}")
        else:
            try:
                _scan_public_demo_text(val, str_field)
            except ValueError:
                reasons.append(f"unsafe_public_value_{str_field}")

    env_sha = receipt["envelope_sha256"]
    if not isinstance(env_sha, str) or not SHA256_HEX_PATTERN.fullmatch(env_sha):
        reasons.append("invalid_envelope_sha256")

    ttl_span = (exp_dt - obs_dt).total_seconds()
    if ttl_span < 1 or ttl_span > 86400:
        reasons.append("invalid_expiry_window")
    if now_dt >= exp_dt:
        reasons.append("receipt_expired")
    if (obs_dt - now_dt).total_seconds() > 30:
        reasons.append("observed_time_in_future")

    guard_state = receipt["guard_state"]
    decision = receipt["decision"]
    agency_level = receipt["agency_level"]

    if guard_state not in {item.value for item in GuardState}:
        reasons.append("invalid_guard_state")
    if decision not in {item.value for item in AuditDecision}:
        reasons.append("invalid_decision")
    if not _is_strict_int(agency_level) or agency_level not in {int(item) for item in AgencyLevel}:
        reasons.append("invalid_agency_level")

    degradation_reasons = receipt["degradation_reasons"]
    refusal_reasons = receipt["refusal_reasons"]
    attempted_tiers = receipt["attempted_tiers"]

    if not _validate_string_list(degradation_reasons):
        reasons.append("invalid_degradation_reasons")
    if not _validate_string_list(refusal_reasons):
        reasons.append("invalid_refusal_reasons")
    if not _validate_attempted_tiers(attempted_tiers):
        reasons.append("invalid_attempted_tiers")

    tokens_reserved = receipt["tokens_reserved"]
    if not _is_strict_int(tokens_reserved) or tokens_reserved < 0:
        reasons.append("invalid_tokens_reserved")

    if decision == AuditDecision.ALLOW_DRAFT.value:
        if guard_state == GuardState.UNKNOWN.value:
            reasons.append("unknown_guard_state_cannot_allow_draft")
        if guard_state == GuardState.DEGRADED.value and not degradation_reasons:
            reasons.append("degraded_state_missing_reasons")
        if guard_state == GuardState.OK.value and degradation_reasons:
            reasons.append("ok_state_cannot_carry_degradation_reasons")
        if isinstance(refusal_reasons, list) and len(refusal_reasons) > 0:
            reasons.append("allow_draft_cannot_carry_refusal_reasons")
        if _is_strict_int(agency_level) and agency_level >= int(AgencyLevel.EXECUTE_REVERSIBLE):
            reasons.append("agency_level_above_public_ceiling")
        sel_tier = receipt["selected_tier_id"]
        sel_model = receipt["selected_model_id"]
        if not isinstance(sel_tier, str) or not sel_tier.strip():
            reasons.append("missing_selected_tier_id")
        if not isinstance(sel_model, str) or not sel_model.strip():
            reasons.append("missing_selected_model_id")
        if not (_is_strict_int(tokens_reserved) and tokens_reserved > 0):
            reasons.append("invalid_tokens_reserved")
        if _validate_attempted_tiers(attempted_tiers):
            if not attempted_tiers or attempted_tiers[-1]["outcome"] != "selected" or attempted_tiers[-1]["tier_id"] != sel_tier:
                reasons.append("attempted_tiers_mismatch_selected_tier")
        out_sha = receipt["output_sha256"]
        if not isinstance(out_sha, str) or not SHA256_HEX_PATTERN.fullmatch(out_sha):
            reasons.append("missing_or_invalid_output_sha256")
        elif expected_draft_text is not None:
            if "HUMAN REVIEW REQUIRED" not in expected_draft_text:
                reasons.append("draft_missing_human_review_banner")
            try:
                _scan_public_demo_text(expected_draft_text, "expected_draft_text")
            except ValueError:
                reasons.append("draft_failed_public_safety_scan")
            if not hmac.compare_digest(sha256_hex(expected_draft_text), out_sha):
                reasons.append("draft_output_sha256_mismatch")
    else:
        if decision == AuditDecision.REFUSE.value and guard_state != GuardState.UNKNOWN.value:
            reasons.append("refuse_requires_unknown_guard_state")
        if decision == AuditDecision.ESCALATE.value and guard_state not in {
            GuardState.DEGRADED.value,
            GuardState.UNKNOWN.value,
        }:
            reasons.append("escalate_requires_degraded_or_unknown_guard_state")
        if receipt["selected_tier_id"] is not None or receipt["selected_model_id"] is not None:
            reasons.append("unexpected_selected_tier_on_non_allow")
        if receipt["output_sha256"] is not None:
            reasons.append("unexpected_output_sha256_on_refusal")
        if not (_is_strict_int(tokens_reserved) and tokens_reserved == 0):
            reasons.append("nonzero_tokens_reserved_on_refusal")
        if not (_validate_string_list(refusal_reasons) and len(refusal_reasons) > 0):
            reasons.append("missing_refusal_reasons_on_non_allow")
        if expected_draft_text is not None:
            reasons.append("unexpected_draft_text_on_non_allow")

    claimed_sha = receipt["receipt_sha256"]
    claimed_hmac = receipt["receipt_hmac_sha256"]
    unsigned = {
        k: v
        for k, v in receipt.items()
        if k not in {"receipt_sha256", "receipt_hmac_sha256"}
    }
    try:
        canonical_bytes = canonical_json_bytes(unsigned)
    except (TypeError, ValueError):
        reasons.append("non_canonical_receipt_payload")
        return False, tuple(reasons)

    if not isinstance(claimed_sha, str) or not SHA256_HEX_PATTERN.fullmatch(claimed_sha):
        reasons.append("invalid_receipt_sha256_format")
    else:
        expected_sha = sha256_hex(canonical_bytes)
        if not hmac.compare_digest(claimed_sha, expected_sha):
            reasons.append("receipt_sha256_mismatch")

    if hmac_key is not None:
        if receipt["auth_mode"] != "hmac-sha256" or not isinstance(claimed_hmac, str) or not SHA256_HEX_PATTERN.fullmatch(claimed_hmac):
            reasons.append("missing_or_invalid_receipt_hmac")
        else:
            expected_hmac = hmac_sha256_hex(hmac_key, canonical_bytes)
            if not hmac.compare_digest(claimed_hmac, expected_hmac):
                reasons.append("receipt_hmac_mismatch")
    else:
        if receipt["auth_mode"] == "hmac-sha256":
            reasons.append("hmac_key_required_for_keyed_receipt")
        elif claimed_hmac is not None:
            reasons.append("unexpected_hmac_on_unkeyed_receipt")

    return (len(reasons) == 0), tuple(reasons)


def synthetic_demo_bundle(*, hmac_key: bytes | None = None) -> dict[str, Any]:
    ref_time = "2026-09-03T12:00:00Z"
    raw_envelope = {
        "schema_version": "1.0",
        "event_id": "synthetic-event-001",
        "event_time": "2026-09-03T11:56:00Z",
        "source_type": "synthetic",
        "source_id": "demo-source-a",
        "purpose": "shift-handoff-audit",
        "data_classification": "synthetic",
        "payload": {
            "station_code": "SYN-STATION-01",
            "late_trailer_count": 2,
            "reviewer_contact": "shift.reviewer@example.invalid",
        },
        "quality": {
            "confidence": 0.91,
            "missing_fields": [],
            "calibration_version": "cal-v1.0",
        },
        "lineage": {
            "producer_version": "smith-poc-1.0.0",
            "retention_class": "ephemeral",
        },
    }
    envelope = validate_event_envelope(raw_envelope, reference_time=ref_time)
    tiers = (
        InferenceTier(
            tier_id="tier-primary",
            model_id="synthetic-pro-v1",
            health_state=GuardState.OK,
            context_window_tokens=16384,
            consecutive_failures=3,
            failure_threshold=3,
            cooldown_until="2026-09-03T12:15:00Z",
            heartbeat_time="2026-09-03T11:59:30Z",
        ),
        InferenceTier(
            tier_id="tier-fallback",
            model_id="synthetic-standard-v1",
            health_state=GuardState.OK,
            context_window_tokens=8192,
            consecutive_failures=0,
            failure_threshold=3,
            heartbeat_time="2026-09-03T11:59:45Z",
            allow_degraded=True,
        ),
    )
    budget = TokenBudget(
        remaining_tokens=6000,
        estimated_input_tokens=900,
        max_output_tokens=600,
        attempt=1,
        max_attempts=3,
    )
    route = route_inference_cascade(
        envelope=envelope,
        tiers=tiers,
        budget=budget,
        agency_level=AgencyLevel.DRAFT_STAGE,
        reference_time=ref_time,
    )
    draft_text = (
        "DRAFT - HUMAN REVIEW REQUIRED\n\n"
        "Synthetic shift handoff note for SYN-STATION-01: 2 late synthetic trailers flagged "
        "for supervisor verification against the approved source system.\n"
    )
    receipt = build_execution_receipt(
        envelope=envelope,
        route=route,
        agency_level=AgencyLevel.DRAFT_STAGE,
        sequence=1,
        observed_time=ref_time,
        ttl_seconds=900,
        prompt_version="P02-v1.4",
        policy_version="safe-use-v2.2",
        draft_text=draft_text,
        hmac_key=hmac_key,
    )
    return {
        "reference_time": ref_time,
        "draft_text": draft_text,
        "receipt": receipt,
    }


def _atomic_write_bytes(destination: Path, content: bytes) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = destination.with_name(f".{destination.name}.{os.getpid()}.tmp")
    try:
        with tmp_path.open("wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, destination)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run the offline synthetic cascade + SHA-256 receipt demonstration",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional path to atomically write the pretty-printed UTF-8 JSON receipt",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.demo:
        sys.stderr.write("ERROR: Pass --demo to run the synthetic offline proof-of-concept.\n")
        return 2
    try:
        bundle = synthetic_demo_bundle()
        receipt = bundle["receipt"]
        valid, reasons = verify_execution_receipt(
            receipt,
            current_time=bundle["reference_time"],
            expected_draft_text=bundle["draft_text"],
        )
        if not valid:
            sys.stderr.write(f"ERROR: Self-verification failed: {reasons}\n")
            return 1
        rendered = (json.dumps(receipt, indent=2, sort_keys=True) + "\n").encode("utf-8")
        if args.output is not None:
            _atomic_write_bytes(args.output, rendered)
        print(
            f"Decision={receipt['decision']} GuardState={receipt['guard_state']} "
            f"Tier={receipt['selected_tier_id']} ReceiptSHA256={receipt['receipt_sha256']}"
        )
        return 0
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"ERROR: {type(exc).__name__}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
