# P-10.2 Proposal: Shared Memory API and LLM-Client Authentication Contract

**Status:** User-approved 2026-11-30; design complete; implementation and provider configuration remain  
**Parent milestone:** P-10, shared API, access scopes, and concurrency  
**Depends on:** Approved P-10.1 caller identity and effective-scope contract  
**This item covers:** the service boundary, request/response contract, client authentication approach, and an optional LLM-tool adapter.  
**Out of scope:** grant-management user interface and ownership administration (specified separately by approved P-10.3), concurrent-write/conflict semantics (specified separately by approved P-10.4), backend schema redesign, parser selection, TERRA compatibility, and implementation.

## 1. Approval record

The user approved the shared API architecture described in this proposal. The approved contract is:

1. a **versioned HTTP/JSON API described with OpenAPI as the canonical memory-service interface**;
2. an optional **MCP adapter** for LLM applications that support MCP, translating approved tools into the same canonical service operations; and
3. **OAuth 2.1/OIDC-compatible bearer authentication for remote clients**, with the memory service acting as a resource server and an external identity provider issuing tokens.

This proposal does not select a particular identity provider, framework, endpoint spelling, or TERRA implementation. It defines the approved boundary and protocol shape. P-10.3 specifies the approved grant/scope administration contract; P-10.4 specifies the approved overlapping-write and conflict-resolution contract. Their implementation and integration remain outstanding.

## 2. Recommendation

Use one provider-neutral memory service behind a stable HTTP/JSON API. Describe that API with OpenAPI so different programming languages can generate clients and validate requests. Add an MCP facade only as a compatibility layer for model clients that need tool discovery and invocation. Both interfaces must call the same application services and authorization checks; neither may access Neo4j directly.

For remote use, have the application establish caller identity and delegate a narrowly scoped token to the memory service. The memory service validates the token, derives the P-10.1 caller context, checks the operation and authorized scope, and then calls the core pipeline. Use an external OAuth/OIDC identity provider rather than building a login/token service into the memory product. Do not forward the inbound access token to TERRA, an LLM, an embedding provider, or another downstream service; each service-to-service handoff needs its own authorized identity and destination check.

The canonical memory API should expose a small number of domain operations, not a generic graph database interface. It should accept source records and queries, return evidence packages and operation status, and route ingestion through the already approved parser, extraction, entity-resolution, write-admission, transaction, and lifecycle paths. It should not accept arbitrary Cypher, raw graph writes, or model-generated scope assignments.

### Why not make MCP the only interface?

MCP is useful for connecting LLM hosts to tools, but the memory service also needs a stable interface for ordinary applications, TERRA integration, evaluation harnesses, maintenance workers, and non-MCP clients. Mem0 currently documents both a REST service and an MCP connector; Graphiti likewise provides reference REST and MCP servers. This supports a shared-core, multiple-adapter pattern. Graphiti explicitly warns that its reference service does not itself supply production authentication, authorization, or tenant isolation, and its recent releases include fixes for database/group-boundary mistakes. These examples support keeping authorization in our common service layer and testing every adapter; they do not establish that either project's interfaces are secure by default. [Mem0 REST API](https://github.com/mem0ai/mem0/blob/main/docs/open-source/features/rest-api.mdx), [Mem0 MCP](https://github.com/mem0ai/mem0/blob/main/docs/platform/mem0-mcp.mdx), [Graphiti service guidance](https://github.com/getzep/graphiti), [Graphiti release history](https://github.com/getzep/graphiti/releases).

## 3. Proposed service boundary

```text
LLM host / application / TERRA adapter / approved worker
             │
             ├── HTTPS REST/JSON + OAuth bearer token (canonical API)
             └── HTTPS MCP tool calls (optional adapter)
                         │
               authentication middleware
                         │
         P-10.1 effective caller and recipient policy
                         │
         domain operation service (no raw graph query)
             ├── source submission → P-16/P-05/P-06/P-06.4/P-04d
             ├── evidence retrieval → P-02/P-07/P-08/P-11 → evidence packet
             └── lifecycle request → P-09 guarded operations
                         │
                 Neo4j-backed core
```

The MCP adapter and REST handler are thin transports. They validate transport syntax, attach verified identity context, call the same domain service, and translate the result to the transport format. They must not implement separate scope logic, duplicate graph queries, or use different default tenants. A request arriving through either interface must have equivalent authorization, lifecycle, provenance, and filtering behavior.

## 4. Client authentication recommendation

### 4.1 Remote applications and LLM hosts

- Use OAuth 2.1/OIDC-compatible authentication with an external identity provider. The service is the protected resource/resource server; it validates each request and derives the authenticated principal and client from verified claims.
- Use delegated user identity when an application acts for a person. Use a distinct service identity for unattended workers. P-10.1's policy decides the resulting effective scopes; API arguments never override them.
- Bind tokens to the memory API's intended audience/resource, validate issuer, tenant, expiry and allowed client, and request only needed operation scopes. Apply current OAuth security guidance for least privilege, token handling, and replay protections as supported by the chosen provider. [OAuth 2.0 Security BCP, RFC 9700](https://www.rfc-editor.org/rfc/rfc9700.html).
- Do not accept credentials in URL query parameters, prompts, tool arguments, or ordinary metadata. Do not forward an incoming token to a downstream LLM or provider.
- The specific issuer, consent configuration, client registration method, token lifetime, and service-to-service flow remain implementation selections after this contract is approved.

### 4.2 MCP over HTTP

If an MCP adapter is enabled over HTTP, follow the MCP authorization specification for the selected pinned protocol version. The MCP server is a resource server: it validates tokens intended for that server and does not issue tokens. Use Protected Resource Metadata/discovery and standard bearer authorization; reject tokens issued for a different resource. MCP's `stdio` transport has no HTTP authorization flow, so limit it to a local, single-user development setup with OS-managed credentials and no network exposure. [MCP authorization specification](https://github.com/modelcontextprotocol/modelcontextprotocol/blob/main/docs/specification/2025-11-25/basic/authorization.mdx), [MCP Python SDK authorization guidance](https://py.sdk.modelcontextprotocol.io/run/authorization/).

Pin a supported protocol/SDK version in an implementation manifest and run compatibility tests before upgrades. MCP versions and SDK behavior are evolving; do not let a client/server version change silently alter authentication, session, tool, or request semantics. The published authorization document and current SDK support lists do not always move in lockstep, so select a version supported by the actual client matrix and verify its matching authorization rules instead of copying a version number from this proposal. [MCP authorization specification](https://github.com/modelcontextprotocol/modelcontextprotocol/blob/main/docs/specification/2025-11-25/basic/authorization.mdx), [MCP SDK protocol-version notes](https://ruby.sdk.modelcontextprotocol.io/protocol-versions/).

### 4.3 Local prototype access

The local prototype can use a development identity issuer or a test identity adapter, but it must exercise the same caller-context and authorization middleware as remote mode. Any test credential must be clearly development-only, isolated to loopback, excluded from source control, and rejected when the service is exposed outside the local host. Do not add a production `AUTH_DISABLED` switch or a shared permanent API key to make integration convenient.

## 5. Canonical operation contract

Endpoint names below are illustrative. The important decisions are the operation semantics, identity source, and pipeline routing; exact paths and schemas belong in the OpenAPI description during implementation.

| Operation | Purpose | Mandatory behavior |
|---|---|---|
| `submit_source` | Submit a conversation turn, document, structured item, or supported source reference | Scope comes from the trusted P-10.1 context; preserve the source envelope; dispatch through P-16 parser routing and the approved P-05/P-06/write-admission path; return a durable request/operation ID and processing state |
| `retrieve_evidence` | Ask the memory system for evidence relevant to a query | Run P-07 directory-first routing and authorized retrieval; return a bounded, source-linked evidence package with provenance, time, uncertainty, and citations; do not return raw graph access or an unbounded dump |
| `get_operation_status` | Check source-processing or requested lifecycle-operation state | Verify the caller can access the operation and its scope; return only status and safe error detail |
| `read_record` | Read a specific authorized record when a product flow needs it | Apply a fresh P-10.1 record/scope check; do not rely on possession of a record ID |
| `request_lifecycle_action` | Archive, restore, rollback, or delete under P-09 | Require the corresponding operation capability and P-09 safeguards; destructive operations must not be exposed as ordinary broad `reset` or `delete-all` calls |

There is no public operation for arbitrary graph mutation, raw Cypher, arbitrary schema changes, permission changes, or global enumeration. Those either remain internal to the approved pipeline or belong behind separately authorized administration interfaces, including the approved P-10.3 grant-administration boundary.

### 5.1 Request context and input rules

- Every request carries a verified authentication credential at the transport layer, a request/correlation ID, and a versioned JSON body. The service constructs the effective access context server-side.
- A request may include an optional scope/graph selector as a requested resource, but P-10.1 must authorize it. It must not accept `user_id`, `tenant_id`, `workspace_id`, `agent_id`, role, or scope from natural-language prompt text or untrusted payload metadata as authority.
- `submit_source` supports the approved heterogeneous source envelope: declared media type, inline payload or authorized source reference, receipt/provenance fields, and optional source metadata. Metadata may describe the source but cannot change ownership, scope, or identity. Large-payload upload mechanics must be compatible with P-03/P-04/P-04d; signed upload URLs or a particular blob API are not selected here.
- A URL in a source record is data, not permission for the memory service to fetch it. Do not perform arbitrary server-side URL fetches. If URL ingestion is later required, use a separate isolated fetch adapter with scheme/host allowlists where practical, private/reserved-address blocking, redirect revalidation, DNS-rebinding-resistant address pinning, strict byte/time limits, and no ambient credentials. Otherwise require the client to upload bytes or submit a previously authorized object reference.
- If direct-to-object-store uploads are selected, issue narrowly scoped, short-lived, single-object upload grants bound to the caller's authorized scope, expected size/type, and operation ID. Verify the resulting object, checksum, size, and declared media type before parsing; prevent overwrite/replay and reauthorize at completion. Exact mechanics remain subject to the P-03/P-04 storage contract.
- Reject unknown security-sensitive fields and unknown MCP tool arguments rather than silently dropping them or applying defaults. This is especially important for scope, graph, operation, and target selectors. Ordinary harmless extension metadata may follow P-03's namespaced extension rule, but must never affect authority or routing.
- `retrieve_evidence` accepts a query and user-facing constraints such as time intent or requested graph/topic hints. It does not accept executable Cypher, SQL, vector filters, arbitrary index names, or tool-produced authorization claims. P-07 validates and compiles any internal query plan.
- Typed request schemas reject malformed security-sensitive fields and excessive payload sizes. Safe, namespaced extension metadata may be retained where the P-03 source contract permits it; unknown fields must never be interpreted as privileges.

### 5.2 Response contract

- Return only information required by the operation. A retrieval result includes a request ID, result status, bounded evidence records, source/citation references, relevant valid/recorded time, uncertainty or evidence gaps, and a continuation marker only if paging is deliberately supported.
- Do not expose internal database IDs, global graph counts, other scopes' directory cards, or hidden object existence unless there is an explicit product need and authorization.
- Source references returned for citations must be opaque and re-authorized when dereferenced. A citation handle is not a bearer credential.
- A successful ingestion request may return `202 Accepted` and an operation ID while processing continues. `get_operation_status` returns a constrained state such as accepted, processing, complete, complete-empty, held/rejected, or retryable failure, consistent with P-04d/P-05/P-06.
- Authenticated evidence and operation-status responses default to `Cache-Control: no-store`; API gateways/CDNs must be configured not to cache these bodies. If a later, measured use case introduces an authorized application cache, it must use the P-11 authorization-epoch/policy-aware keying and explicit invalidation rules. HTTP cache directives are privacy protections in conforming caches, not protection against a compromised intermediary or network eavesdropping. [RFC 9111, HTTP Caching](https://www.rfc-editor.org/rfc/rfc9111.html).
- If paging is implemented, continuation tokens are opaque, short-lived, integrity-protected, and bound to the authenticated principal, effective scope, query/filter, API version, and relevant authorization epoch. Replaying a cursor under another caller or changed policy must not disclose results; reauthorize each page.
- Errors must not include source text, prompts, tokens, hidden scope IDs, Cypher, provider secrets, or cross-scope existence details.

## 6. MCP adapter contract and boundaries

Offer MCP only as an optional adapter for compatible LLM hosts. The adapter should expose a small allowlisted tool set, for example:

- `retrieve_evidence(query, time_intent?, topic_hint?)` → calls canonical `retrieve_evidence`.
- `submit_source(source_payload_or_reference, declared_type, source_metadata?)` → calls canonical `submit_source` and returns an operation ID; does not directly create graph nodes/edges.
- `get_operation_status(operation_id)` → calls canonical status lookup after authorizing both caller and operation scope.

Archive/restore/rollback/delete tools should be omitted from the ordinary model-facing tool list by default. If a product later needs them, expose them as separate, explicitly authorized operations with human confirmation where the P-09 policy requires it. Never expose scope/grant administration or raw graph queries as model tools.

MCP tool descriptions and annotations may help a host present a tool as read-only or destructive, but those labels are hints and are not authorization. Server-side operation policy is authoritative. MCP security research reports caller-identity confusion, persistent authorization assumptions, tool-description injection, and cross-tool attack paths; this supports narrow tool exposure, per-request identity, and independent server authorization. Treat these findings as evolving research evidence, not proof that every MCP deployment is insecure. [Caller Identity Confusion in MCP Systems, 2026 preprint](https://arxiv.org/abs/2603.07473), [Systematic Analysis of MCP Security, 2025 preprint](https://arxiv.org/abs/2508.12538), [MCP tool-annotation security guidance](https://blog.modelcontextprotocol.io/posts/2026-03-16-tool-annotations/).

## 7. Versioning, retries, and errors

- Version the external API path (for example, `/v1`) independently from the graph payload schema versions in P-03. The public API major version must not change silently when a record schema evolves.
- Publish an OpenAPI description as the source for documentation, generated client types, request validation, and contract tests. OpenAPI is language-agnostic and intended to let clients understand HTTP operations without inspecting the server implementation. [OpenAPI Specification](https://spec.openapis.org/oas/).
- Preserve request IDs/idempotency keys for source submissions and lifecycle calls, following P-04d's durable transaction and retry contract. Same key with a different payload or scope must be rejected as a conflict; client retries must reuse the original key. P-10.2 does not choose concurrent-write conflict/rebase behavior.
- Do not automatically retry a destructive lifecycle action with a new key. Query operation status using the original request ID after an ambiguous timeout.
- Use consistent transport-level outcomes, with non-revealing bodies: `400` malformed request, `401` missing/invalid credential, `403` authenticated but unauthorized (or non-disclosing `404` where object existence must be hidden), `404` absent/hidden operation, `409` idempotency-key mismatch or later-defined version conflict, `413` payload too large, `429` rate limit, and `5xx` temporary service failure. Exact error envelope and retry headers remain OpenAPI implementation details.
- Bound request size, query complexity, result size, page size, and processing time. Return a clear retryability classification and safe `Retry-After` where appropriate. Do not turn a timeout into unscoped fallback retrieval.
- Bind each idempotency key, request digest, operation ID, and status lookup to the authenticated principal/client and effective scope. A caller who guesses another operation ID or reuses a key from another scope receives a non-disclosing denial; status polling always performs fresh authorization. Keep these bindings consistent with P-04d rather than creating a second idempotency implementation.
- Treat forwarded identity headers (`X-User-ID`, tenant/workspace headers, `Forwarded`, and similar) as untrusted unless they arrive from a specifically configured trusted proxy. The edge proxy must strip client-supplied copies and set its own values; the application must reject ambiguous duplicate authorization/identity headers and must never infer a principal from an arbitrary network header.
- Authenticated API responses must not be cached by shared intermediaries. Apply the same rule to citations and status responses; a citation handle is not a cache key or authorization grant.
- Define deprecation and migration rules: support a documented compatibility window, log client/API versions without logging private content, and reject unsupported breaking versions explicitly.

## 8. Failure modes and mitigations

| Predictable failure | Prevention/detection | Safe response/recovery | Residual risk |
|---|---|---|---|
| Missing, expired, wrong-audience, or wrong-issuer token | Verify credential on each request, including issuer/tenant/audience/client/expiry; use the approved identity library/provider | Return authentication failure before storage/index/cache access | Identity-provider outage reduces availability |
| Token from one user/client is reused for another user's memory | Build P-10.1 context from validated claims; never accept identity from body/tool args; authorize operation and scope on every request | Deny without revealing target existence | Compromised application that legitimately holds another user's delegation remains a risk |
| MCP tool call is treated as authenticated only because MCP server was approved once | Require per-request HTTP auth and P-10.1 effective context; do not use persistent connection authorization as a substitute | Reject unauthenticated/expired request; reauthorize tool operation | Host/client behavior varies; compatibility tests needed |
| OAuth token is forwarded to TERRA/model/vector provider | Prohibit token pass-through; acquire destination-specific service credentials and check P-10.1 recipient policy | Stop handoff and log a content-free policy failure | Incorrect downstream credential plumbing can still leak data |
| API request supplies a forged user/scope/graph ID | Scope is server-derived; request scope is only a resource selector; schema rejects protected identity fields | Reject or ignore untrusted fields and record the attempt | New endpoints may accidentally reintroduce mass assignment |
| Raw Cypher or arbitrary filters enter through tool arguments | Expose typed operations only; parameterized allowlisted plans inside P-07; input-size/complexity limits | Reject invalid plan before DB call | Bugs in new service methods can bypass the shared query layer |
| REST and MCP adapters apply different authorization or database configuration | Both call the same domain service; contract tests compare behavior across transports; single config source | Disable the faulty adapter and route via the working canonical interface | Adapter drift can reappear after later changes |
| Tool description or annotation is poisoned or misleading | Treat tool metadata as untrusted UX text; expose minimal tools; enforce server policy regardless of hints | Remove/disable changed tool; audit artifact and deployment version | A compromised host can still prompt the model to misuse authorized tools |
| Model can enumerate all nodes through search or pagination | Do not provide list-all by default; separate bulk/export capability; bound evidence and page size; log/query-rate anomaly signals | Deny bulk access without grant; rate-limit extraction-like patterns | An authorized user can accumulate facts through repeated legitimate queries |
| Write request moves data across scopes through metadata/update | Pin scope from trusted context; no generic metadata patch of identity fields; explicit transfer requires both-scope grants (P-10.1) | Reject mutation and preserve prior scope; audit | Every import/update code path must be covered, including generated SDK methods |
| Duplicate ingestion after lost response | P-04d request-key idempotency; status lookup by original ID; digest/scope match | Return original operation state or conflict on mismatched replay | Clients that discard their key may submit semantically duplicate material |
| Client retries deletion/archive with a new key and repeats side effects | P-09 operation semantics plus stable key/status lookup; no blind retry of destructive calls | Query operation state; do not repeat until reconciled | Client implementation can still ignore protocol guidance |
| Stale OpenAPI/client schema omits a required security field or sends obsolete fields | Generate clients from a pinned contract; CI contract checks; reject invalid security-critical fields; compatibility matrix | Return explicit version/schema error; upgrade client | Older clients may remain unavailable during rollout |
| MCP protocol/SDK upgrade changes auth/session behavior | Pin protocol and SDK; reviewed upgrade with regression suite; reject unsupported protocol version | Keep prior verified version or disable adapter until validation passes | Security fixes may require timely updates, so pinning requires a patch process |
| API error reveals whether a foreign record/graph exists | Consistent non-disclosing error policy; tests compare unauthorized versus nonexistent object responses | Return generic not-found/denied response | Timing or aggregate usage can remain a side channel |
| API is flooded or used for expensive broad queries | Per-client/scope quotas, request/result budgets, bounded timeouts, audit metrics | `429` or safe incomplete status; protect foreground memory service | Aggressive limits can create false denials and need calibration |
| Health/metrics endpoint reveals deployment, scope or data counts | Health endpoint returns only readiness/liveness; operational metrics require admin auth and avoid private labels | Restrict or disable detailed diagnostics | Infrastructure telemetry can still expose operational metadata |
| MCP stdio server is exposed remotely or inherits broad environment secrets | Limit stdio to local single-user development; provide only required env credentials; package/command allowlist | Stop process and rotate exposed credentials | Local host compromise remains outside API authorization boundary |
| One client can call lifecycle/admin operations because all tools share a token | Operation-level scopes/capabilities; separate admin/lifecycle routes and credentials; server ignores client tool hints | Deny at route/service gate; audit attempted escalation | Coarse token scopes may still be too broad until P-10.3 grant administration is specified |
| A submitted URL makes the service fetch localhost, cloud metadata, or an internal service (SSRF), including via redirects or DNS rebinding | Do not fetch arbitrary URLs; use an isolated, credential-free fetch adapter only if required; validate each redirect and resolved address and pin the connection to the checked address; block private/reserved ranges and cap bytes/time | Reject the source or hold it for client-side upload/approved connector processing | Network/DNS/library behavior can change; allowlisted public hosts may still serve malicious content |
| Presigned upload is replayed, overwrites another object, exceeds limits, or is completed under a different scope | Bind a short-lived grant to one object, caller/scope, operation, size/type; verify checksum and actual content; prevent overwrite and reauthorize completion | Reject/quarantine object; expire grant; keep it out of parsing/graph pipeline | Object-store policy/configuration errors remain possible |
| Client spoofs identity through proxy headers or ambiguous duplicate headers | Trust identity headers only from configured proxies; strip/overwrite at ingress; reject duplicates/invalid forwarding chains; derive principal from verified token claims | Fail closed before directory, cache, or graph access | Misconfigured proxy chains or compromised gateway can still assert a false identity |
| MCP argument typo silently drops a scope selector and uses a default graph | Reject unknown arguments; never default a missing required scope; validate the final effective scope centrally before every read/write | Return a safe argument error and make no storage call | Tool schemas and generated clients can drift; regression testing is required |
| Authenticated evidence/status is reused by a shared proxy cache | Return `Cache-Control: no-store`; disable CDN/API-gateway caching for authenticated content; if application caching is later added, follow P-11 auth-epoch keys | Purge affected cache and invalidate relevant epochs after configuration error | `no-store` cannot control malicious/compromised intermediaries or network eavesdropping |
| Operation ID, idempotency key, or paging cursor is replayed across callers/scopes or after access revocation | Bind each token to principal/client/scope/query and authorization epoch; reauthorize every status/page request; return non-disclosing errors | Deny and log content-free event; expire cursor/key as policy requires | Revocation races and copied data already returned remain residual risks |
| Decompression bomb, misleading media type, oversized archive, or parser resource exhaustion enters through API/upload | Enforce compressed and decompressed size, nesting, file-count, CPU/time limits; inspect actual format in P-16; quarantine unsupported or ambiguous objects | Hold/reject before graph write and return safe status | Parser bugs and novel file formats require ongoing patching and corpus tests |
| Browser-based client enables cross-origin or cookie/CSRF access accidentally | Prefer bearer tokens in authorization headers for API clients; if cookie-backed browser access is later added, require explicit origin allowlist, CSRF defenses, and no wildcard credentialed CORS | Reject untrusted origins/requests; disable browser mode until tested | Browser/client configuration and extensions can still expose authorized content |
| A new webhook/callback feature is abused to send memory or trigger internal fetches | Do not include arbitrary callbacks in P-10.2; if later required, use separately authorized registered destinations, signed events, replay protection, and no caller-controlled fetch target | Disable delivery and retain pollable operation status | Registered destination compromise remains possible |

This covers the main predictable API and adapter failure classes, not every software defect or compromised endpoint. P-10.1 remains the authority model; P-04d owns write transaction/idempotency mechanics; P-09 owns archive/delete semantics; P-07 owns safe retrieval planning; P-13 owns TERRA adaptation and actual model routing.

## 9. Evaluation and acceptance checks

Before enabling the API for multiple clients, include these checks in P-15's integrated plan:

1. **Authorization parity:** identical user/client/operation/scope requests through REST and MCP yield identical allow/deny and evidence visibility.
2. **No direct storage path:** inspect network/service accounts to show clients cannot connect directly to Neo4j or bypass the domain service.
3. **Credential tests:** missing, malformed, expired, wrong issuer, wrong audience, wrong client, revoked, and wrong-operation tokens fail before any graph/vector/cache lookup.
4. **Caller-field tampering:** attempts to override user, tenant, scope, graph, role, or recipient in JSON, query text, MCP arguments, source metadata, and tool output never change server-established authority.
5. **MCP boundary:** unauthenticated HTTP requests receive the protocol-required authentication challenge; per-request token expiry/revocation blocks later tool calls; tool annotations are ignored by the authorization layer.
6. **Operation isolation:** submit, retrieve, read-by-ID, status, lifecycle, admin, export, and list operations each require their separate policy capability.
7. **Safe write path:** source submission passes through parser routing, extraction, entity resolution, write admission, P-04d, and source/scope checks; no direct graph mutation is reachable.
8. **Idempotency:** response-loss replay with the same key returns the same operation; mismatched digest/scope conflicts; destructive action retry does not duplicate effects.
9. **Error/privacy behavior:** unauthorized and nonexistent IDs do not disclose foreign graph contents; raw queries, tokens, prompts and source content do not appear in errors/logs.
10. **Protocol upgrade:** pinned client/server versions negotiate as expected; unsupported versions fail clearly; upgrade regression checks run before roll-out.
11. **Load and budgets:** bounded large payload, high result count, pagination, expensive query, rate limit, and timeout cases protect service availability without silently changing scope.
12. **Model handoff:** evidence returned for TERRA or another model follows the P-10.1 recipient check, and the API never forwards caller credentials to a provider.
13. **Source URL/upload boundary:** internal, loopback, metadata, redirect, DNS-rebinding, oversized, decompression-bomb, content-type mismatch, and cross-scope upload cases never reach parsing or graph writes without the approved checks.
14. **Proxy identity:** forged/duplicate identity headers and requests through an untrusted proxy never alter caller identity; only the configured trusted ingress can provide forwarding metadata.
15. **Unknown tool arguments:** misspelled or unexpected MCP arguments fail closed; no missing/invalid scope silently falls back to a default graph.
16. **Cross-caller replay:** idempotency keys, operation IDs, citations, and continuation tokens cannot be replayed across principals/scopes or after authorization changes; status and page requests reauthorize.
17. **HTTP cache:** authenticated evidence/status/citation responses are not stored or reused by shared caches; any application cache is tested against P-11 scope and authorization-epoch changes.
18. **Browser boundary:** if browser clients are enabled, test allowed and disallowed origins, credentialed CORS, CSRF, and token storage; otherwise confirm browser/cookie mode is disabled.

Proposed security acceptance is zero unauthorized records, source text, graph facts, or lifecycle operations crossing either adapter in the deterministic corpus. This is a finite test result, not a claim of universal security. Measure false denials, API latency, provider/auth outages, client compatibility, request size, and total processing cost alongside security.

## 10. Relationship to accepted decisions and remaining work

- **P-10.1:** accepted caller identity and effective-scope policy are mandatory inputs; P-10.2 does not reopen them.
- **P-02/P-07:** directory-first, scope-filtered graph routing and bounded retrieval remain unchanged; API clients cannot skip them.
- **P-03/P-05/P-06/P-16:** source input remains heterogeneous and parser-routed; caller submissions do not become accepted graph facts directly.
- **P-04/P-04d:** Neo4j remains behind the service; ingestion stays transactional, idempotent, and outbox-aware under the approved P-04d design.
- **P-09:** lifecycle calls keep approved archive/rollback/deletion safeguards and need operation-specific authorization.
- **P-11/P-12:** cache and background work must pass the same authorization policy; workers use a separate scoped identity.
- **P-13:** TERRA still requires compatibility and recipient review; this API neither replaces TERRA nor assumes it is already adaptable.
- **P-10.3:** scope/grant administration, user invitations/sharing, ownership transfer, and recovery roles remain separate.
- **P-10.4:** concurrent-write semantics and conflicting updates remain separate.
- **Post-prototype agent extension:** API interoperability does not by itself provide full agent tool/action authorization; that work remains mandatory after prototype experiments.

## 11. Decisions and configuration still open

1. **Approved:** use a canonical, versioned REST/JSON memory API described with OpenAPI, with an optional thin MCP adapter for compatible LLM hosts.
2. Select the OAuth/OIDC provider, client registration and delegated/service-to-service flows during implementation planning; the approved design should remain provider-neutral.
3. Decide which clients (applications, TERRA, evaluation harness, external LLMs) receive REST access, MCP access, or both.
4. Decide whether source upload is inline, service-uploaded, or via authorized object references; preserve P-03 source envelope and P-04 storage boundaries.
5. Pin API and MCP protocol versions after checking the actual target client matrix and security support.
6. Define rate/size/time limits from P-04g and P-15 measurements.
7. Decide which lifecycle calls, if any, are available to user-facing clients; bulk export and scope administration should not be ordinary model tools.
8. Specify TERRA as a downstream recipient only after P-13 confirms its adapter and data handling path.

## 12. Research and implementation references

### Standards and protocol specifications

- **OpenAPI Specification:** language-neutral description for discovering and generating HTTP API clients. [Official specification](https://spec.openapis.org/oas/).
- **OAuth 2.0 Security Best Current Practice, RFC 9700:** resource/audience restriction, minimum privileges, and replay protections where supported. [RFC](https://www.rfc-editor.org/rfc/rfc9700.html).
- **Model Context Protocol authorization specification:** HTTP resource-server role, OAuth discovery and audience-bound token requirements. Use a pinned supported protocol version at implementation. [Specification](https://github.com/modelcontextprotocol/modelcontextprotocol/blob/main/docs/specification/2025-11-25/basic/authorization.mdx).
- **RFC 9111, HTTP Caching:** defines `no-store` and restrictions on shared reuse of authenticated responses; used here to specify safe response defaults, while recognizing the RFC's warning that this alone is not a complete privacy guarantee. [RFC](https://www.rfc-editor.org/rfc/rfc9111.html).
- **OWASP API Security Top 10 (2023):** includes object/function authorization, unrestricted resource consumption, SSRF, security misconfiguration, and unsafe API consumption as API risk classes. [OWASP API Security Top 10](https://api-security.owasp.org/editions/2023/en/0x00-header/).
- **OWASP Server-Side Request Forgery Prevention Cheat Sheet:** informs the disabled-by-default URL fetch rule, redirect/address validation, and DNS-rebinding mitigation. [OWASP guidance](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html).

### Papers

- **Give Them an Inch and They Will Take a Mile: Understanding and Measuring Caller Identity Confusion in MCP-Based AI Systems (2026 preprint):** reports risks from persistent authorization assumptions and missing caller/per-tool checks. Supports explicit identity on requests and capability checks; findings are preliminary research, not proof about every implementation. [Paper](https://arxiv.org/abs/2603.07473).
- **Systematic Analysis of MCP Security (2025 preprint):** catalogs direct/indirect tool injection and cross-tool attack classes. Supports narrow tool exposure and treating tool metadata/content as untrusted. [Paper](https://arxiv.org/abs/2508.12538).

### Repositories and implementation examples

- **Mem0:** separate REST and MCP integration paths over memory operations; demonstrates the multi-adapter pattern and current endpoint/auth choices. [REST API](https://github.com/mem0ai/mem0/blob/main/docs/open-source/features/rest-api.mdx), [MCP integration](https://github.com/mem0ai/mem0/blob/main/docs/platform/mem0-mcp.mdx).
- **Graphiti:** reference REST and MCP services over a shared graph-memory core; its README states production deployments need their own auth, authorization, tenant isolation and input controls. Recent release notes document fixes involving database selection and group isolation. [Repository](https://github.com/getzep/graphiti), [releases](https://github.com/getzep/graphiti/releases).
- **Graphiti issue #1932:** documents a reported MCP case where an unknown/misspelled group argument was silently ignored and a default group was searched or written. This is a concrete reason for rejecting unknown security-sensitive tool arguments and missing-scope defaults. [Issue](https://github.com/getzep/graphiti/issues/1932).

## 13. Approved API contract summary

The approved contract uses a canonical, versioned HTTP/JSON memory API described with OpenAPI, with an optional thin MCP adapter for compatible LLM hosts. Authenticate remote requests through an external OAuth/OIDC identity provider; derive caller identity and scope under P-10.1; keep graph storage and all authorization checks behind the shared domain service; and expose only source submission, scoped evidence retrieval, status, and separately guarded lifecycle operations. Do not make MCP, a model's tool metadata, a static shared key, or direct Neo4j connectivity the security boundary.

## 14. Adversarial completeness audit

A second-pass review added the source-fetch/upload, proxy-header, cache, cross-caller replay, unknown-tool-argument, parser-resource, browser, and callback scenarios above. The changes follow OWASP API risk categories and SSRF guidance, RFC 9111's authenticated-response caching rules, and a concrete Graphiti MCP issue in which an unknown group argument was silently discarded and a default group was used. The Graphiti report is an implementation-specific issue, not a claim that every MCP server behaves this way. [OWASP API Security Top 10](https://api-security.owasp.org/editions/2023/en/0x00-header/), [OWASP SSRF Prevention](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html), [RFC 9111](https://www.rfc-editor.org/rfc/rfc9111.html), [Graphiti issue #1932](https://github.com/getzep/graphiti/issues/1932).

With these additions, the contract covers the main predictable failure classes at the shared API/LLM-tool boundary, but it is not a universal security guarantee. Implementation defects, compromised identity providers/proxies/storage providers, malicious authorized clients, cumulative disclosure through individually authorized queries, external provider retention, timing side channels, and data already returned remain residual risks. The P-10.2 design is approved; implementation, provider configuration, integration with P-10.1/P-10.3/P-10.4/P-13, and adversarial verification remain. This audit is not an implementation or security certification.
