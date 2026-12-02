# M2 — Core Contracts and Caller Context

**Status:** Complete.
**Governing plan:** [`../../../48_prototype_implementation_plan.md`](../../../48_prototype_implementation_plan.md)
**Approved design sources:** [`../../../06_main_architecture.md`](../../../06_main_architecture.md), [`../../../09_heterogeneous_memory_record_design.md`](../../../09_heterogeneous_memory_record_design.md), [`../../../34_p10_1_caller_identity_scope_proposal.md`](../../../34_p10_1_caller_identity_scope_proposal.md), [`../../../35_p10_2_shared_memory_api_contract_proposal.md`](../../../35_p10_2_shared_memory_api_contract_proposal.md), and [`../../../46_prototype_implementation_reference.md`](../../../46_prototype_implementation_reference.md).

## Goal and boundary

Define the shared Python data contracts before storage, ingestion, retrieval, or API behavior is built. This module does not authenticate a real caller, evaluate grants, store data, define the M3 semantic record schemas, or change the approved architecture.

## Implemented contracts

`prototype/src/memory_service/core/contracts.py` defines:

- `PrincipalContext` and `CallerContext`: issuer-namespaced principal and client identities, complete delegation identity/expiry fields when delegation is present, and a request context that verifies its identity matches the policy evaluation.
- `EffectiveAccess`: the server-computed allow/deny/indeterminate outcome, operation, allowed scopes, policy version, grant epoch, evaluation time, and reason code. An allow cannot be created without a principal, policy and grant versions, and at least one scope. Only an explicit allow matching both the operation and scope permits work.
- `SourceItem`: required source/scope IDs, exactly one inline JSON value or durable payload reference, declared media type (including `unknown`), aware receipt time, provenance, digest, extensible metadata, parent/container locator, and source supersession link.
- `ProcessingRun`: separate parser/extractor attempt with tool/config versions, source link, outcome, warnings and outputs. Time ordering and completion state are checked.
- `MemoryRecord`: the approved common wrapper, including version, type-specific JSON payload, one or more evidence links, direct/derived label, recorded time, explicit valid-time status, validation state, optional bounded confidence, lifecycle state, and scope. Type-specific semantic schemas remain M3.
- `EvidenceRef` and `Locator`: source and optional memory IDs plus modality-neutral source-relative coordinates.
- `GraphDirectoryEntry`: graph/scope IDs, topic description, entity aliases, relation/topic labels, time coverage, lifecycle state, and generation marker. It is explicitly routing metadata, not evidence or permission.
- `PolicyDecision`, `ValidationResult`, and `OperationStatus`: common decision and operation result shapes.
- `directory_entries_for_access`: fail-closed filtering that returns cards only for an allowed directory-search operation and only within server-authorized scopes.
- `record_scope_matches_sources`: requires a memory's scope to match every source scope at this baseline. This conservative rule rejects implicit scope widening or combining records from different scopes; any future explicit narrowing needs an approved scope relationship and tests.

Contract models and their nested JSON values are recursively immutable and reject undeclared top-level fields. JSON lists/dictionaries are frozen in memory and converted back to ordinary JSON arrays/objects when serialized. Extensibility is confined to explicitly designated JSON payload/metadata/locator objects. Timestamps must include a timezone. Unknown source media types and unknown semantic payloads remain representable.

## Scope and authority boundaries

These Python types represent trusted internal application state; later API code must not deserialize a user-supplied scope, role, query plan, or model output directly into `EffectiveAccess`. M13 must connect a real trusted identity boundary and policy evaluator. Until then, contracts and tests prove only the data-level invariants, not authentication or system security.

M2 does not infer scope hierarchy. Where M2 can compare scopes, a memory or directory entry is eligible only when its scope ID appears in the server-authorized set. Source-to-record scope inheritance, source existence, grant freshness and authorization at graph transitions must be enforced by the later write/retrieval modules against authoritative records.

The in-memory contract prevents edits to both fields and nested JSON. It is not a durable append-only store; M5/M10 must still ensure that persisted source envelopes are immutable and corrections append a new source/revision instead of modifying the original.

## Checks

The test suite covers payload exclusivity (including explicit JSON null), JSON scalar fidelity and invalid non-finite numbers, timezone requirements, source immutability at the model-field level, extra-field rejection, processing timestamp order, evidence-required memory records, explicit unknown valid time, authorization default-deny and operation matching, directory scope filtering, source-scope non-widening, delegation field completeness, and status/decision round trips.

## Known boundary for the next modules

- M3 will add the approved per-family payload schemas and versioned relation registry; M2 intentionally treats a typed payload as versioned JSON.
- Cross-record persistence checks (the referenced source exists, scope matches persisted source scopes, evidence locator resolves, directory generation matches) require storage/service context and will be enforced at the relevant M5, M8–M12 and M15 boundaries. M2 provides the conservative scope-equality function, but it cannot verify IDs against stored records yet.
- Real identity issuer/audience/signature validation and grant resolution remain M13/P-10 integration work; no local fake identity is being presented as production authorization.
- Delegated agent action/tool permission remains the previously approved post-prototype extension; M2 only carries principal/client/delegation identity.

## M1–M2 consistency audit correction

The audit found and fixed two implementation/documentation gaps before proceeding to M3:

1. The runtime path guard originally checked only the `prototype/` folder, while its documented rule said it checked the whole repository. It now checks the repository root itself and all descendants for each runtime path. Eight rejection cases, one valid external-path case, and two overlapping data/log cases are executable regression tests.
2. Pydantic's frozen models did not by themselves freeze nested dictionaries and lists. Contract models now recursively freeze nested JSON while serializing back to ordinary JSON arrays and objects. Tests cover nested payload, provenance, and source-metadata mutation attempts and a JSON round trip.

The M1 record also had an outdated sentence saying M2 could begin; it now says M2 is complete and M3 is next. The current implementation and status records agree.

## M2 result

All 33 tests pass, including the M1 runtime and path-safety regression checks. Ruff lint/format and lockfile checks pass. The checks were repeated in a clean virtual environment built from the committed lock. Detailed commands and commit hashes are in the module completion report and Git history.

## M1–M2 consistency audit correction

The audit found and fixed two implementation/documentation gaps before proceeding to M3:

1. The runtime path guard originally checked only the `prototype/` folder, while its documented rule said it checked the whole repository. It now checks the repository root itself and all descendants for each runtime path. Eight rejection cases and one valid external-path case are executable regression tests.
2. Pydantic's frozen models did not by themselves freeze nested dictionaries and lists. Contract models now recursively freeze nested JSON while serializing back to ordinary JSON arrays and objects. Tests cover nested payload, provenance, and source-metadata mutation attempts and a JSON round trip.

The M1 record also had an outdated sentence saying M2 could begin; it now says M2 is complete and M3 is next. The current implementation and status records agree.

### Commands run

```powershell
uv lock
uv sync --locked --all-groups
uv run pytest
uv run ruff check src tests scripts
uv run ruff format --check src tests scripts
uv lock --check
```

The same locked sync and checks were repeated in a fresh virtual environment under `%TEMP%`. All passed. No Neo4j or external model was needed for M2. The only service endpoint remains `GET /health` from M1. The consistency audit added 11 PowerShell-backed checks for the M1 runtime path guard and data/log separation, bringing the total suite to 33.

### Files changed

- `prototype/src/memory_service/core/contracts.py`
- `prototype/tests/unit/test_core_contracts.py`
- `prototype/tests/security/test_runtime_setup_paths.py`
- `prototype/scripts/load-local-env.ps1` (corrected repository-root path guard)
- `prototype/pyproject.toml` and `prototype/uv.lock` (Pydantic is now a direct pinned dependency because the contracts import it directly)
- `README.md` and `48_prototype_implementation_plan.md` (current module status)
- This M2 module record.

### Commits

- `2f616d0` — implement core memory and caller contracts, tests, and direct Pydantic pin.
- `8849ec6` — record the M2 decisions and verification results.
- `e390c4c` — update the repository status to M2 complete and M3 next.
- Audit correction commits will be listed after they are pushed.

All three commits were pushed to `origin/main`.
