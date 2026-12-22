# Synthetic Smith Agent Runtime Guard Prototype

This offline standard-library Python prototype demonstrates the fail-closed execution and audit controls described in [Smith Agent Baseline](../../smith-agent.md) and [Integrated Operations Architecture](../../integrated-operations-architecture.md):

1. **Shared Event Envelope v1.0 validator (`validate_event_envelope`):** enforces schema invariants, UTC freshness windows, `data_classification == "synthetic"`, and public-demo data safety across both keys and values (reserved `.invalid` addresses/hosts only; rejects URL userinfo tricks, internationalized `@` identifiers, tracking-shaped contiguous or separated digits, IPv4/IPv6 literals, local filesystem paths, and non-finite floats).
2. **Three-state inference cascade router (`route_inference_cascade`):** models tier health explicitly as `OK`, `DEGRADED`, or `UNKNOWN` (boolean health flags and duplicate tier IDs are rejected), re-verifies event freshness at routing time, and binds the route result to the canonical envelope digest. `UNKNOWN` or stale-heartbeat tiers never route; open circuit breakers fail over loudly with recorded `degradation_reasons`; context-window overflows, exhausted token budgets, and exhausted retry ceilings escalate explicitly instead of truncating or silently approving; agency levels above `2` (`DRAFT_STAGE`) are refused in public prototype mode.
3. **Deterministic SHA-256 / HMAC-SHA256 execution receipt (`build_execution_receipt` / `verify_execution_receipt`):** binds event ID, envelope SHA-256, source ID, sequence, observed time, bounded expiry window (`<= 86400s`), selected tier/model, prompt/policy versions, and draft SHA-256 into a canonical JSON receipt. Unkeyed `receipt_sha256` acts as a reproducibility checksum; passing an out-of-repo `hmac_key` enables cryptographic `HMAC-SHA256` origin verification. Note that single-receipt verification is stateless; replay prevention across runs requires a persistent consumer store of `(source_id, event_id, sequence)` or receipt digests. Every allowed draft must carry `HUMAN REVIEW REQUIRED`.

It makes no network calls, reads no real employee or operational data, and takes no autonomous actions.

```bash
# macOS / Linux
python3 runtime_guard.py --demo
python3 -m unittest discover -s tests -v

# Windows
python runtime_guard.py --demo
python -m unittest discover -s tests -v
```
