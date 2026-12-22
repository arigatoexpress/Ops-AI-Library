from __future__ import annotations

import copy
import json
import math
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

PROTOTYPE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROTOTYPE_DIR))

from runtime_guard import (  # noqa: E402
    AgencyLevel,
    AuditDecision,
    GuardState,
    InferenceTier,
    TokenBudget,
    build_execution_receipt,
    canonical_json_bytes,
    format_utc_timestamp,
    route_inference_cascade,
    sha256_hex,
    synthetic_demo_bundle,
    validate_event_envelope,
    verify_execution_receipt,
)

REF_TIME = "2026-09-03T12:00:00Z"
TEST_HMAC_KEY = b"synthetic-demo-hmac-key-32-bytes!"


def make_valid_raw_envelope() -> dict[str, object]:
    return {
        "schema_version": "1.0",
        "event_id": "synthetic-event-001",
        "event_time": "2026-09-03T11:55:00Z",
        "source_type": "synthetic",
        "source_id": "demo-source-a",
        "purpose": "shift-handoff-audit",
        "data_classification": "synthetic",
        "payload": {
            "station_code": "SYN-STATION-01",
            "late_trailer_count": 2,
            "reviewer_contact": "shift.reviewer@example.invalid",
            "reference_doc": "policy-ref-synthetic-01",
        },
        "quality": {
            "confidence": 0.92,
            "missing_fields": [],
            "calibration_version": "cal-v1.0",
        },
        "lineage": {
            "producer_version": "smith-poc-1.0.0",
            "retention_class": "ephemeral",
        },
    }


def make_primary_and_fallback_tiers() -> tuple[InferenceTier, InferenceTier]:
    primary = InferenceTier(
        tier_id="tier-primary",
        model_id="synthetic-pro-v1",
        health_state=GuardState.OK,
        context_window_tokens=16384,
        consecutive_failures=0,
        failure_threshold=3,
        cooldown_until=None,
        heartbeat_time="2026-09-03T11:59:30Z",
        max_heartbeat_age_seconds=120,
        allow_degraded=False,
    )
    fallback = InferenceTier(
        tier_id="tier-fallback",
        model_id="synthetic-standard-v1",
        health_state=GuardState.OK,
        context_window_tokens=8192,
        consecutive_failures=0,
        failure_threshold=3,
        cooldown_until=None,
        heartbeat_time="2026-09-03T11:59:45Z",
        max_heartbeat_age_seconds=120,
        allow_degraded=True,
    )
    return primary, fallback


class EnvelopeValidationTests(unittest.TestCase):
    def test_golden_valid_envelope_parses_cleanly(self) -> None:
        envelope = validate_event_envelope(make_valid_raw_envelope(), reference_time=REF_TIME)
        self.assertEqual(envelope.event_id, "synthetic-event-001")
        self.assertEqual(envelope.data_classification, "synthetic")
        self.assertAlmostEqual(envelope.confidence, 0.92)
        self.assertEqual(envelope.missing_fields, ())
        self.assertEqual(len(envelope.canonical_sha256()), 64)

    def test_rejects_non_synthetic_classification_and_unknown_keys(self) -> None:
        raw = make_valid_raw_envelope()
        raw["data_classification"] = "internal"
        with self.assertRaisesRegex(ValueError, "data_classification"):
            validate_event_envelope(raw, reference_time=REF_TIME)

        extra = make_valid_raw_envelope()
        extra["unexpected_field"] = "boom"
        with self.assertRaisesRegex(ValueError, "Unexpected envelope fields"):
            validate_event_envelope(extra, reference_time=REF_TIME)

    def test_rejects_stale_future_and_naive_timestamps(self) -> None:
        stale = make_valid_raw_envelope()
        stale["event_time"] = "2026-09-03T11:30:00Z"
        with self.assertRaisesRegex(ValueError, "stale"):
            validate_event_envelope(stale, reference_time=REF_TIME, max_age_seconds=900)

        future = make_valid_raw_envelope()
        future["event_time"] = "2026-09-03T12:05:00Z"
        with self.assertRaisesRegex(ValueError, "future"):
            validate_event_envelope(future, reference_time=REF_TIME, max_future_skew_seconds=30)

        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            format_utc_timestamp(datetime(2026, 9, 3, 12, 0, 0))

    def test_rejects_boolean_nan_huge_int_or_out_of_bounds_confidence(self) -> None:
        for bad_conf in (True, False, math.nan, math.inf, -0.01, 1.01, 10**1000):
            raw = make_valid_raw_envelope()
            quality = dict(raw["quality"])  # type: ignore[arg-type]
            quality["confidence"] = bad_conf
            raw["quality"] = quality
            with self.assertRaises(ValueError):
                validate_event_envelope(raw, reference_time=REF_TIME)

    def test_rejects_adversarial_url_userinfo_key_leaks_ipv6_unicode_emails_and_paths(self) -> None:
        unsafe_payloads = [
            {"reviewer_contact": "manager@company.com"},
            {"reviewer_contact": "alice@m\u00fcnchen.de"},
            {"alice@company.com": "hidden-in-key"},
            {"portal": "https://alice.invalid:@evil.com/path"},
            {"portal": "//portal.example.com/path"},
            {"portal": "https://portal.example.com/path"},
            {"tracking_hint": "123456789012345"},
            {"tracking_sep": "1234-5678-9012-345"},
            {"endpoint_v4": "192.0.2.44"},
            {"endpoint_v6": "2001:db8::1"},
            {"local_etc": "/etc/passwd"},
            {"local_posix": "/home/operator/data.json"},
            {"bad_metric": float("nan")},
        ]
        for bad_payload in unsafe_payloads:
            raw = make_valid_raw_envelope()
            raw["payload"] = bad_payload
            with self.assertRaises(ValueError, msg=f"Failed to reject unsafe payload: {bad_payload}"):
                validate_event_envelope(raw, reference_time=REF_TIME)


class CascadeRouterTests(unittest.TestCase):
    def test_golden_primary_tier_routes_with_ok_state(self) -> None:
        envelope = validate_event_envelope(make_valid_raw_envelope(), reference_time=REF_TIME)
        primary, fallback = make_primary_and_fallback_tiers()
        budget = TokenBudget(
            remaining_tokens=10000,
            estimated_input_tokens=1200,
            max_output_tokens=800,
            attempt=1,
            max_attempts=3,
        )
        result = route_inference_cascade(
            envelope=envelope,
            tiers=(primary, fallback),
            budget=budget,
            agency_level=AgencyLevel.DRAFT_STAGE,
            reference_time=REF_TIME,
        )
        self.assertEqual(result.decision, AuditDecision.ALLOW_DRAFT)
        self.assertEqual(result.guard_state, GuardState.OK)
        self.assertEqual(result.selected_tier_id, "tier-primary")
        self.assertEqual(result.tokens_reserved, 2000)
        self.assertEqual(result.degradation_reasons, ())
        self.assertEqual(result.envelope_sha256, envelope.canonical_sha256())

    def test_bans_boolean_health_state_and_duplicate_tier_ids(self) -> None:
        with self.assertRaisesRegex(ValueError, "GuardState"):
            InferenceTier(
                tier_id="bad-bool",
                model_id="synthetic-v1",
                health_state=True,  # type: ignore[arg-type]
                context_window_tokens=4096,
                heartbeat_time=REF_TIME,
            )

        envelope = validate_event_envelope(make_valid_raw_envelope(), reference_time=REF_TIME)
        primary, _ = make_primary_and_fallback_tiers()
        budget = TokenBudget(remaining_tokens=5000, estimated_input_tokens=500, max_output_tokens=500)
        with self.assertRaisesRegex(ValueError, "Duplicate tier_id"):
            route_inference_cascade(
                envelope=envelope,
                tiers=(primary, primary),
                budget=budget,
                agency_level=AgencyLevel.DRAFT_STAGE,
                reference_time=REF_TIME,
            )

    def test_rechecks_envelope_freshness_at_routing_time(self) -> None:
        envelope = validate_event_envelope(make_valid_raw_envelope(), reference_time=REF_TIME)
        primary, fallback = make_primary_and_fallback_tiers()
        budget = TokenBudget(remaining_tokens=5000, estimated_input_tokens=500, max_output_tokens=500)
        with self.assertRaisesRegex(ValueError, "stale"):
            route_inference_cascade(
                envelope=envelope,
                tiers=(primary, fallback),
                budget=budget,
                agency_level=AgencyLevel.DRAFT_STAGE,
                reference_time="2026-09-03T13:00:00Z",
            )

    def test_unknown_or_stale_primary_falls_back_loudly_never_silently(self) -> None:
        envelope = validate_event_envelope(make_valid_raw_envelope(), reference_time=REF_TIME)
        _, fallback = make_primary_and_fallback_tiers()
        unknown_primary = InferenceTier(
            tier_id="tier-primary",
            model_id="synthetic-pro-v1",
            health_state=GuardState.UNKNOWN,
            context_window_tokens=16384,
            heartbeat_time="2026-09-03T11:59:30Z",
        )
        budget = TokenBudget(remaining_tokens=5000, estimated_input_tokens=1000, max_output_tokens=500)
        result = route_inference_cascade(
            envelope=envelope,
            tiers=(unknown_primary, fallback),
            budget=budget,
            agency_level=AgencyLevel.DRAFT_STAGE,
            reference_time=REF_TIME,
        )
        self.assertEqual(result.decision, AuditDecision.ALLOW_DRAFT)
        self.assertEqual(result.selected_tier_id, "tier-fallback")
        self.assertEqual(result.guard_state, GuardState.DEGRADED)
        self.assertTrue(any("tier-primary" in item for item in result.degradation_reasons))

    def test_all_unknown_or_stale_heartbeats_refuse_fail_closed(self) -> None:
        envelope = validate_event_envelope(make_valid_raw_envelope(), reference_time=REF_TIME)
        stale_tier = InferenceTier(
            tier_id="tier-stale",
            model_id="synthetic-pro-v1",
            health_state=GuardState.OK,
            context_window_tokens=16384,
            heartbeat_time="2026-09-03T11:40:00Z",
            max_heartbeat_age_seconds=120,
        )
        unknown_tier = InferenceTier(
            tier_id="tier-unknown",
            model_id="synthetic-backup-v1",
            health_state=GuardState.UNKNOWN,
            context_window_tokens=8192,
            heartbeat_time=None,
        )
        budget = TokenBudget(remaining_tokens=5000, estimated_input_tokens=500, max_output_tokens=500)
        result = route_inference_cascade(
            envelope=envelope,
            tiers=(stale_tier, unknown_tier),
            budget=budget,
            agency_level=AgencyLevel.RECOMMEND,
            reference_time=REF_TIME,
        )
        self.assertEqual(result.decision, AuditDecision.REFUSE)
        self.assertEqual(result.guard_state, GuardState.UNKNOWN)
        self.assertIsNone(result.selected_tier_id)
        self.assertEqual(result.tokens_reserved, 0)

    def test_open_circuit_breaker_blocks_primary_and_half_open_probe_marks_degraded(self) -> None:
        envelope = validate_event_envelope(make_valid_raw_envelope(), reference_time=REF_TIME)
        _, fallback = make_primary_and_fallback_tiers()
        open_primary = InferenceTier(
            tier_id="tier-primary",
            model_id="synthetic-pro-v1",
            health_state=GuardState.OK,
            context_window_tokens=16384,
            consecutive_failures=3,
            failure_threshold=3,
            cooldown_until="2026-09-03T12:10:00Z",
            heartbeat_time="2026-09-03T11:59:30Z",
        )
        budget = TokenBudget(remaining_tokens=5000, estimated_input_tokens=800, max_output_tokens=400)
        routed = route_inference_cascade(
            envelope=envelope,
            tiers=(open_primary, fallback),
            budget=budget,
            agency_level=AgencyLevel.DRAFT_STAGE,
            reference_time=REF_TIME,
        )
        self.assertEqual(routed.selected_tier_id, "tier-fallback")
        self.assertEqual(routed.guard_state, GuardState.DEGRADED)
        self.assertTrue(any("circuit_breaker_open" in r for r in routed.degradation_reasons))

        half_open_primary = InferenceTier(
            tier_id="tier-primary",
            model_id="synthetic-pro-v1",
            health_state=GuardState.OK,
            context_window_tokens=16384,
            consecutive_failures=3,
            failure_threshold=3,
            cooldown_until="2026-09-03T11:58:00Z",
            heartbeat_time="2026-09-03T11:59:30Z",
        )
        probed = route_inference_cascade(
            envelope=envelope,
            tiers=(half_open_primary, fallback),
            budget=budget,
            agency_level=AgencyLevel.DRAFT_STAGE,
            reference_time=REF_TIME,
        )
        self.assertEqual(probed.selected_tier_id, "tier-primary")
        self.assertEqual(probed.guard_state, GuardState.DEGRADED)
        self.assertIn("half_open_circuit_probe", probed.degradation_reasons)

    def test_context_window_token_budget_and_retry_ceiling_guards(self) -> None:
        envelope = validate_event_envelope(make_valid_raw_envelope(), reference_time=REF_TIME)
        primary, fallback = make_primary_and_fallback_tiers()

        huge_context = TokenBudget(
            remaining_tokens=50000,
            estimated_input_tokens=15000,
            max_output_tokens=4000,
        )
        ctx_res = route_inference_cascade(
            envelope=envelope,
            tiers=(primary, fallback),
            budget=huge_context,
            agency_level=AgencyLevel.DRAFT_STAGE,
            reference_time=REF_TIME,
        )
        self.assertEqual(ctx_res.decision, AuditDecision.ESCALATE)
        self.assertIsNone(ctx_res.selected_tier_id)

        over_budget = TokenBudget(
            remaining_tokens=900,
            estimated_input_tokens=600,
            max_output_tokens=500,
        )
        bud_res = route_inference_cascade(
            envelope=envelope,
            tiers=(primary, fallback),
            budget=over_budget,
            agency_level=AgencyLevel.DRAFT_STAGE,
            reference_time=REF_TIME,
        )
        self.assertEqual(bud_res.decision, AuditDecision.ESCALATE)
        self.assertIn("token_budget_exhausted", bud_res.refusal_reasons)

        exhausted_retries = TokenBudget(
            remaining_tokens=5000,
            estimated_input_tokens=500,
            max_output_tokens=500,
            attempt=4,
            max_attempts=3,
        )
        ret_res = route_inference_cascade(
            envelope=envelope,
            tiers=(primary, fallback),
            budget=exhausted_retries,
            agency_level=AgencyLevel.DRAFT_STAGE,
            reference_time=REF_TIME,
        )
        self.assertEqual(ret_res.decision, AuditDecision.ESCALATE)
        self.assertIn("retry_ceiling_exhausted_escalate_to_human", ret_res.refusal_reasons)

    def test_agency_level_above_draft_stage_is_refused_in_public_prototype(self) -> None:
        envelope = validate_event_envelope(make_valid_raw_envelope(), reference_time=REF_TIME)
        primary, fallback = make_primary_and_fallback_tiers()
        budget = TokenBudget(remaining_tokens=5000, estimated_input_tokens=400, max_output_tokens=400)

        for disallowed in (AgencyLevel.EXECUTE_REVERSIBLE, AgencyLevel.EXECUTE_CONSEQUENTIAL):
            res = route_inference_cascade(
                envelope=envelope,
                tiers=(primary, fallback),
                budget=budget,
                agency_level=disallowed,
                reference_time=REF_TIME,
            )
            self.assertEqual(res.decision, AuditDecision.REFUSE)
            self.assertEqual(res.tokens_reserved, 0)
            self.assertIn("agency_level_exceeds_public_prototype_ceiling", res.refusal_reasons)

    def test_missing_evidence_fields_in_envelope_refuse_fail_closed(self) -> None:
        raw = make_valid_raw_envelope()
        quality = dict(raw["quality"])  # type: ignore[arg-type]
        quality["missing_fields"] = ["trailer_arrival_timestamp"]
        raw["quality"] = quality
        envelope = validate_event_envelope(raw, reference_time=REF_TIME)
        primary, fallback = make_primary_and_fallback_tiers()
        budget = TokenBudget(remaining_tokens=5000, estimated_input_tokens=400, max_output_tokens=400)
        res = route_inference_cascade(
            envelope=envelope,
            tiers=(primary, fallback),
            budget=budget,
            agency_level=AgencyLevel.DRAFT_STAGE,
            reference_time=REF_TIME,
        )
        self.assertEqual(res.decision, AuditDecision.REFUSE)
        self.assertEqual(res.guard_state, GuardState.UNKNOWN)


class ExecutionReceiptTests(unittest.TestCase):
    def test_golden_deterministic_sha256_and_hmac_receipt_verification(self) -> None:
        bundle = synthetic_demo_bundle(hmac_key=TEST_HMAC_KEY)
        receipt = bundle["receipt"]
        self.assertEqual(receipt["auth_mode"], "hmac-sha256")
        self.assertTrue(receipt["human_review_required"])

        valid, reasons = verify_execution_receipt(
            receipt,
            current_time="2026-09-03T12:05:00Z",
            expected_draft_text=bundle["draft_text"],
            hmac_key=TEST_HMAC_KEY,
        )
        self.assertTrue(valid, msg=f"Unexpected verification failure: {reasons}")

        # Wrong HMAC key or swapped draft text fails closed
        ok_bad_key, reasons_key = verify_execution_receipt(
            receipt,
            current_time="2026-09-03T12:05:00Z",
            expected_draft_text=bundle["draft_text"],
            hmac_key=b"wrong-hmac-key-of-at-least-16-b!",
        )
        self.assertFalse(ok_bad_key)
        self.assertIn("receipt_hmac_mismatch", reasons_key)

        ok_bad_draft, reasons_draft = verify_execution_receipt(
            receipt,
            current_time="2026-09-03T12:05:00Z",
            expected_draft_text="DRAFT - HUMAN REVIEW REQUIRED\n\nSwapped body.",
            hmac_key=TEST_HMAC_KEY,
        )
        self.assertFalse(ok_bad_draft)
        self.assertIn("draft_output_sha256_mismatch", reasons_draft)

    def test_rejects_mismatched_envelope_and_route_context_binding(self) -> None:
        env_a = validate_event_envelope(make_valid_raw_envelope(), reference_time=REF_TIME)
        raw_b = make_valid_raw_envelope()
        raw_b["event_id"] = "synthetic-event-002"
        env_b = validate_event_envelope(raw_b, reference_time=REF_TIME)
        primary, fallback = make_primary_and_fallback_tiers()
        budget = TokenBudget(remaining_tokens=8000, estimated_input_tokens=600, max_output_tokens=400)
        route_a = route_inference_cascade(
            envelope=env_a,
            tiers=(primary, fallback),
            budget=budget,
            agency_level=AgencyLevel.DRAFT_STAGE,
            reference_time=REF_TIME,
        )
        with self.assertRaisesRegex(ValueError, "route context does not match"):
            build_execution_receipt(
                envelope=env_b,
                route=route_a,
                agency_level=AgencyLevel.DRAFT_STAGE,
                sequence=1,
                observed_time=REF_TIME,
                ttl_seconds=600,
                prompt_version="P02-v1.4",
                policy_version="safe-use-v2.2",
                draft_text="DRAFT - HUMAN REVIEW REQUIRED\n\nBody.",
            )

    def test_requires_human_review_banner_on_allowed_drafts(self) -> None:
        envelope = validate_event_envelope(make_valid_raw_envelope(), reference_time=REF_TIME)
        primary, fallback = make_primary_and_fallback_tiers()
        budget = TokenBudget(remaining_tokens=8000, estimated_input_tokens=600, max_output_tokens=400)
        route = route_inference_cascade(
            envelope=envelope,
            tiers=(primary, fallback),
            budget=budget,
            agency_level=AgencyLevel.DRAFT_STAGE,
            reference_time=REF_TIME,
        )
        with self.assertRaisesRegex(ValueError, "HUMAN REVIEW REQUIRED"):
            build_execution_receipt(
                envelope=envelope,
                route=route,
                agency_level=AgencyLevel.DRAFT_STAGE,
                sequence=1,
                observed_time=REF_TIME,
                ttl_seconds=600,
                prompt_version="P02-v1.4",
                policy_version="safe-use-v2.2",
                draft_text="Unlabeled draft text without mandatory review notice.",
            )

    def test_detects_forged_cross_field_invariants_bool_tokens_and_oversized_ttl(self) -> None:
        bundle = synthetic_demo_bundle()
        base = bundle["receipt"]

        def rehash(mutated: dict[str, object]) -> dict[str, object]:
            unsigned = {k: v for k, v in mutated.items() if k not in {"receipt_sha256", "receipt_hmac_sha256"}}
            mutated["receipt_sha256"] = sha256_hex(canonical_json_bytes(unsigned))
            return mutated

        # 1. Forged UNKNOWN + ALLOW_DRAFT (even when re-hashed!)
        forged_unknown = copy.deepcopy(base)
        forged_unknown["guard_state"] = "UNKNOWN"
        ok_unk, reasons_unk = verify_execution_receipt(rehash(forged_unknown), current_time=REF_TIME)
        self.assertFalse(ok_unk)
        self.assertIn("unknown_guard_state_cannot_allow_draft", reasons_unk)

        # 2. Forged DEGRADED without degradation_reasons
        forged_silent = copy.deepcopy(base)
        forged_silent["guard_state"] = "DEGRADED"
        forged_silent["degradation_reasons"] = []
        ok_sil, reasons_sil = verify_execution_receipt(rehash(forged_silent), current_time=REF_TIME)
        self.assertFalse(ok_sil)
        self.assertIn("degraded_state_missing_reasons", reasons_sil)

        # 3. Forged REFUSE with boolean tokens_reserved=False (False == 0 trap!)
        forged_bool_tok = copy.deepcopy(base)
        forged_bool_tok["decision"] = "REFUSE"
        forged_bool_tok["guard_state"] = "UNKNOWN"
        forged_bool_tok["selected_tier_id"] = None
        forged_bool_tok["selected_model_id"] = None
        forged_bool_tok["output_sha256"] = None
        forged_bool_tok["tokens_reserved"] = False
        forged_bool_tok["refusal_reasons"] = ["all_tiers_unavailable_or_unknown"]
        ok_bt, reasons_bt = verify_execution_receipt(rehash(forged_bool_tok), current_time=REF_TIME)
        self.assertFalse(ok_bt)
        self.assertIn("invalid_tokens_reserved", reasons_bt)

        # 4. Forged multi-year TTL window (> 86400s)
        forged_ttl = copy.deepcopy(base)
        forged_ttl["expires_at"] = "2029-09-03T12:00:00Z"
        ok_ttl, reasons_ttl = verify_execution_receipt(rehash(forged_ttl), current_time=REF_TIME)
        self.assertFalse(ok_ttl)
        self.assertIn("invalid_expiry_window", reasons_ttl)

        # 5. Non-string keys rejected by canonical_json_bytes
        with self.assertRaisesRegex(ValueError, "non-string JSON key"):
            canonical_json_bytes({1: "bad"})  # type: ignore[dict-item]

    def test_cli_demo_writes_verified_lf_json_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_path = Path(tmp_dir) / "receipt.json"
            proc = subprocess.run(
                [sys.executable, str(PROTOTYPE_DIR / "runtime_guard.py"), "--demo", "--output", str(out_path)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("ALLOW_DRAFT", proc.stdout)
            raw_bytes = out_path.read_bytes()
            self.assertNotIn(b"\r\n", raw_bytes)
            saved = json.loads(raw_bytes.decode("utf-8"))
            valid, reasons = verify_execution_receipt(saved, current_time=REF_TIME)
            self.assertTrue(valid, msg=f"CLI receipt failed verification: {reasons}")


if __name__ == "__main__":
    unittest.main()
