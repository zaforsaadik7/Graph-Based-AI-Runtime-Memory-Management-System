# P-10.1 Proposal: Caller Identity and Effective Memory Access Scope

**Status:** User-approved 2026-11-30; design complete; implementation and identity-provider configuration remain  
**Parent milestone:** P-10, shared API, access scopes, and concurrency  
**This proposal covers:** identifying the caller for a memory operation and determining which memory scopes that caller may access.  
**Out of scope:** API endpoints and wire format, authentication-provider selection, concurrent-write conflict policy, full agent action/tool authorization, and production deployment details beyond requirements that affect this contract.

## 1. Approval record

The user approved the prototype and production-suitable contract below for establishing caller identity and authorization before any memory directory, graph, index, cache, source record, or derived memory is searched or returned. Implementation, identity-provider configuration, and adversarial verification remain outstanding.

This is a proposal, not a claim that authentication or authorization has been implemented. P-07 already requires scope-filtered directory-first retrieval and revalidation. P-09 requires an authorized caller for archive, restore, rollback, and deletion. P-11 requires authorization-aware cache validation. P-10.1 defines the trusted input those approved components need.

## 2. Recommendation in brief

For every operation, the memory service should receive a **trusted caller context** from the application boundary, resolve it to stable internal principal and client identities, and ask a policy component for the exact authorized memory scopes and operations. The service then filters the graph directory by those scopes before candidate discovery. It must recheck scope and operation permission at authoritative record fetch, edge/path traversal, cache use, and immediately before evidence is passed to any downstream processor, including the answer LLM and TERRA grader.

Use an explicit policy decision of **allow**, **deny**, or **indeterminate**. Only `allow` proceeds. Missing, expired, malformed, conflicting, or unverifiable identity/scope information is `indeterminate` and fails closed. A query, retrieved record, generated query plan, model identity, display name, graph name, semantic similarity, or entity match never grants authority.

Represent sharing as explicit grants to a named principal/client/workspace relationship. Use default-deny; when applicable policy rules conflict, an explicit deny wins. Do not infer sharing from common topic, common user name, common agent, graph connectivity, or membership in the same application. Keep the authorization policy independent of Neo4j query text and enforce it in the application service, with database credentials and network restrictions as additional defense in depth.

## 3. Why this is a prerequisite contract

The approved retrieval pipeline starts with an authorized-scope filter over graph-directory cards, and then requires scope checks on returned records and each traversed edge. P-10.1 therefore supplies a prerequisite to P-07 rather than redesigning retrieval. It also supplies P-09's requirement that lifecycle actions be authorized, and P-11's requirement that cached evidence be invalidated or rejected when authorization changes.

Recent primary research treats authorization as a retrieval-time property. PermRAG formalizes retrieval from caller-authorized security domains. Authorization-First Retrieval (AFR) argues that authorization must constrain the candidate set before learned components consume retrieved content; its controlled evaluation reports structural leakage in retrieve-then-filter pipelines and eliminates that class of leakage by construction in its evaluated setup. A 2026 preprint on retrieval-pivot attacks specifically studies how a permitted vector seed can lead graph expansion into cross-tenant neighborhoods, supporting authorization checks at every transition rather than only at the initial search. These results support the ordering and transition-check recommendations; they do not prove this design is secure without implementation and testing. [PermRAG, NeurIPS 2025](https://proceedings.neurips.cc/paper_files/paper/2025/file/754612bde73a8b65ad8743f1f6d8ddf6-Paper-Conference.pdf), [Authorization-First Retrieval, TrustNLP 2026](https://aclanthology.org/2026.trustnlp-main.15.pdf), [Retrieval Pivot Attacks in Hybrid RAG, 2026 preprint](https://arxiv.org/abs/2602.08668).

Implementation examples also show why the scope contract must be explicit and tested. Mem0 exposes user, agent, app, and run identifiers as filter dimensions and documents that combinations, filter operators, and search behavior have specific semantics. AgentScope's Mem0 example distinguishes strict per-agent silos from user-shared memory. These are useful implementation patterns, not evidence that metadata filters alone provide a complete security boundary. [Mem0 filter API](https://github.com/mem0ai/mem0/blob/main/docs/api-reference/memory/search-memories.mdx), [AgentScope Mem0 scoping example](https://github.com/agentscope-ai/agentscope/blob/main/examples/long_term_memory/mem0/README.md).

For identity assertions, OAuth 2.0 Security Best Current Practice recommends restricting credentials to the intended resource and the minimum required privileges, and discusses replay resistance. This is relevant if OAuth is selected; it does not make OAuth mandatory for P-10.1. [RFC 9700](https://www.rfc-editor.org/rfc/rfc9700.html). Microsoft's Azure RAG sample demonstrates per-document security filtering and also documents an ACL inheritance limitation in its ingestion path. This is a warning that authorization metadata must come from a validated source-system permission calculation, not an incomplete parser assumption. [Azure Search OpenAI demo ACL guide](https://github.com/azure-samples/azure-search-openai-demo/blob/main/docs/login_and_acl.md).

## 4. Terms in plain language

- **Principal:** the person, service, or agent identity on whose authority an operation is being requested. Use stable internal IDs, not a mutable display name or email string.
- **Client:** the registered application or integration making the request (for example, a particular LLM-backed assistant). A model name by itself is not a trusted client identity.
- **Memory scope:** the security boundary that owns a set of graphs and records, such as one user's private memory or a workspace's explicitly shared memory.
- **Grant:** a policy entry that says a principal/client may perform particular operations in a scope, optionally with conditions or expiry.
- **Effective access context:** the server-created result of checking the authenticated principal, client, requested operation, delegation, and applicable grants. It is the only scope input retrieval or mutation code may use.
- **Authentication:** establishing which principal/client presented a valid credential. **Authorization:** deciding what that established principal/client may do. A valid login alone does not authorize access to every graph.

## 5. Proposed identity and authorization flow

1. **Receive identity only from a trusted application boundary.** The calling application validates its session/credential and passes a verifiable identity assertion to the memory service. P-10.1 does not choose OAuth, OIDC, API keys, or a particular identity provider; P-10's API work will specify that interface.
2. **Validate and normalize the identity.** Resolve the assertion to stable internal IDs for the human/service principal and registered client. Validate issuer, tenant, intended audience/resource, expiry/not-before, signature or equivalent proof, and revocation state as supported by the chosen protocol. Reject expired, malformed, unknown, revoked, replayed where detectable, wrong-audience, or conflicting identities. Preserve the identity-provider issuer/tenant namespace so IDs from different issuers cannot collide.
3. **Resolve delegation explicitly.** If an LLM or agent acts for a person, record both the human principal and the registered client/agent identity, plus the delegation basis and expiry. Never trust a `user_id`, `workspace_id`, `agent_id`, role, or scope supplied only in query text or model output. Do not treat model-generated text as a credential.
4. **Authorize the requested operation and recipient.** Evaluate principal, client, delegation, operation (separate capabilities for directory search, record read, graph traversal, write, archive, restore, rollback, delete, scope grant/revocation, bulk listing/export, and audit access), target scope, purpose, and policy conditions. Ordinary search/read does not imply permission for bulk enumeration/export or grant administration. Separately confirm that every downstream recipient that will receive protected data (answer model, TERRA grader, reranker, embedding service, cache, background worker, or observability sink) is an approved processor for that scope and purpose. A caller's right to read a memory does not automatically mean every model/provider may receive it. A requested scope or model is a resource selector, not proof of permission. Return allow/deny/indeterminate and the policy version used.
5. **Construct an immutable effective access context.** The trusted service creates a request-bound context containing normalized identities, allowed scope IDs and operations, approved processing destinations/purpose, authorization/policy version, issue/expiry time, and a request correlation ID. Callers and LLMs cannot edit it. Keep the context in server-side request state, not in free-form prompt content.
6. **Filter the graph dictionary first.** P-02 directory cards are searched only within the effective authorized scope set, before exact, lexical, vector, or other candidate discovery. Do not reveal unauthorized graph names, summaries, counts, or existence through errors or timing-sensitive diagnostics where practical.
7. **Revalidate throughout retrieval.** On fetching authoritative records, following each graph edge/path, resolving source evidence, consulting caches, and preparing the evidence packet, verify the requested operation and scope against authoritative metadata. Never rely only on a directory/index filter or a model-produced candidate ID.
8. **Authorize each processing handoff.** Before any query, memory text, embedding, reranked candidate, or evidence packet is sent to an LLM, grader, embedding/reranking service, cache, background worker, or logging/telemetry sink, check that the destination is approved for the scope and purpose. Send only the minimum data needed for that stage. If a destination is not approved, use an approved local/provider alternative if configured, or stop without sending the data.
9. **Revalidate before exposing evidence.** Immediately before evidence enters a model context, confirm that every record and source in the packet remains authorized under the current policy version and that the destination is still approved. Define this successful final check as the authorization decision point for that handoff. If membership or destination policy changed before that point, discard and restart under the new context or fail closed. A revocation after a handoff cannot retract data already received by that processor; it must block subsequent handoffs and requests.
10. **Apply the same boundary to writes and lifecycle operations.** Every write is scoped by the trusted request context; extracted entities, payload metadata, user-supplied IDs, or model output cannot reassign the target scope. Moving a record between scopes is a separate privileged transfer: require authority over both source and destination, preserve provenance, audit the move, and prevent a period in which either scope can read it without a valid grant. Background work uses a registered service identity, a recorded initiating principal when relevant, a bounded purpose/scope, and a fresh authorization check at execution and commit; an old user's session is not silently reused as worker authority. Archive, restore, rollback, and delete use the operation-specific grant, then follow P-09 mechanics. This does not decide P-10 concurrency behavior.
11. **Record a privacy-minimal audit event.** Log principal/client IDs, operation, recipient/processor ID when data leaves the service, allowed scope IDs or a protected scope reference, policy version, decision, and correlation ID. Do not put raw credentials, full sensitive prompts, or retrieved private content in routine authorization logs.

### 5.1 Effective scope rule

Do not implement scope as a simple union of user, agent, and workspace IDs. A union can accidentally broaden access, while a hard-coded intersection can reject legitimate delegated/shared cases. Instead, evaluate explicit grants using a policy function:

`decision = authorize(principal, client, delegation, operation, requested_scope, purpose, recipient, policy_version)`

The function returns the exact authorized scope IDs for this operation and recipient. A workspace scope is available only when an explicit membership/delegation grant permits it; private user scope remains private unless there is an explicit share. For the prototype, make grants scope-level; represent a selectively shared record as a separate controlled scope unless a concrete requirement justifies resource-level ACLs. If a request contains multiple principals or scope selectors, the policy must define their combination; ambiguous combinations are denied until the caller narrows the request. Do not merge grants by an implicit union, and apply default-deny/deny-overrides. Delegation must not be transitive or more powerful than the grantor's own allowed operations unless an explicit policy separately authorizes that service capability.

## 6. Scope model for this architecture

The following are **possible scope dimensions**, not a mandate that every deployment use all of them:

| Dimension | Intended meaning | Default rule |
|---|---|---|
| User/principal | Private memories belonging to one person or service identity | Private to that principal unless explicitly shared |
| Client/agent | Provenance and optional isolation for a registered assistant or agent | Does not by itself create permission to read another principal's memories |
| Workspace/project | Memories intentionally shared by a named group | Access only through an explicit, current grant |
| Run/session | Short-lived request/conversation partition or provenance | Not a substitute for user/workspace authorization; expiry does not delete durable memory by itself |
| Graph | Topic/work-area partition already described by P-02 | Inherits its owning scope; graph selection cannot broaden scope |

An object should have one authoritative owning scope in the prototype. If sharing is required, represent it with explicit grants or a controlled shared scope, not by duplicating scope labels and interpreting them inconsistently. The precise owner/share encoding belongs with the P-04 schema implementation check and P-10 API contract; this proposal fixes the security semantics, not property names or Cypher syntax.

## 7. Sharing, derived memories, and graph links

- **Default private:** a memory belongs to the scope under which its source was admitted. Shared application infrastructure does not mean shared user memory.
- **Explicit sharing:** a user or workspace administrator with the appropriate grant may share a scope or selected record according to policy. A grant identifies who may read or mutate, for which operations, and when it expires or is revoked.
- **No authority through edges:** an edge between two records does not authorize traversal across scopes. A traversed path is usable only if every record, edge, and evidence item is authorized for the caller. If the path crosses a boundary, stop unless there is a valid explicit grant for every item.
- **Derived record scope:** a summary or derived memory cannot become visible to a broader audience than its evidence. Default rule: the derived record inherits the narrowest common audience of all contributing evidence. If there is no safe common audience, do not create a cross-scope derived record; retain separate scoped outputs or keep it query-time only. This aligns with P-12's source-linked summaries and scope/deletion requirements.
- **Shared fact with independent evidence:** if the same public/non-sensitive fact is separately evidenced in two scopes, do not silently merge private provenance or expose either source. Any future declassification/public-scope workflow requires a separate explicit policy decision.
- **Identity/entity resolution:** matching two people or entities in P-06 never merges their access scopes. Entity identity and authorization identity are separate decisions.

## 8. Revocation, stale state, and caches

Authorization can change while a graph, index, cache, or derived summary still contains old material. Therefore:

1. Maintain a monotonically changing authorization/policy version (or equivalent revocation epoch) for affected principals/scopes.
2. Bind cache entries and derived retrieval artifacts to the relevant scope IDs and authorization version, as required by P-11. A cache hit is not a grant.
3. On revocation, reject old-version results immediately at the read boundary; invalidate/rebuild cached or indexed artifacts asynchronously as cleanup. The online rejection must not wait for cleanup.
4. If the authorization service is unavailable, its response is stale, or the version cannot be checked, fail closed for private memory. Do not fall back to an unscoped search.
5. If permissions change during a retrieval, revalidate immediately before model exposure. If the source cannot be revalidated, discard the packet.
6. Apply P-09 deletion and backup-replay behavior independently of access revocation. Authorization revocation removes access; it is not by itself a data-deletion request.

P-11 already owns cache structure and invalidation mechanics. P-10.1 adds the required authorization identity/version inputs; it does not reopen P-11's approved cache design.

## 9. Failure modes, prevention, and recovery

| Foreseeable failure | Prevention/detection | Safe response and recovery | Residual risk |
|---|---|---|---|
| Caller spoofs a user/workspace/agent ID in a prompt or request field | Ignore untrusted scope fields; resolve only verified identity assertions; tamper tests | Deny or replace with server-derived identity; never search using the supplied value | Application integration may incorrectly label an untrusted field as trusted |
| Valid credential is issued by the wrong tenant, for another API, or to another client | Validate issuer/tenant, audience/resource, expiry, signature/proof, and client binding; use least privilege and replay-resistant protocol features where supported | Reject before policy evaluation or memory lookup; rotate/revoke a compromised credential | Protocol-specific validation errors and stolen credentials remain operational risks |
| User identity is valid but calling agent/service is not approved to act for them | Authenticate principal and client separately; require explicit, bounded delegation with allowed operations/scopes and expiry | Deny; do not substitute the service's broader privileges for the user's authority | Delegation administration can still be misconfigured |
| Valid user but unauthorized workspace | Operation- and scope-specific grants; default private; explicit sharing | Deny before directory lookup; return a non-revealing denial | Incorrectly administered grants remain possible |
| LLM is tricked to switch tenant or ask for a guessed graph ID | LLM output is data only; server context is immutable; scope check precedes ID resolution | Keep original authorized scopes; reject out-of-scope ID without returning whether it exists | Prompt injection can still influence permitted actions or answers; it cannot be the authority source |
| Retrieval filters candidates but fetches records by ID without scope checks | Mandatory authoritative revalidation at fetch and each traversal hop; test direct-ID access | Drop unauthorized candidates and fail if evidence coverage is no longer sufficient | Bugs in a shared storage adapter can bypass checks unless all access paths are centralized |
| A permitted vector/lexical seed pivots through graph links into a forbidden scope | Reauthorize every graph expansion transition and both edge endpoints, not only the initial seed; include cross-scope pivot fixtures | Stop at the boundary before reading neighbor payload or source; discard any contaminated packet | A new traversal/index path can omit the shared authorization guard unless covered by common service APIs |
| Unauthorized graph names/counts leak through directory or errors | Scope-filter directory before ranking; generic not-found/denied behavior; avoid global counts | Return only authorized directory entries and a generic denial | Timing and operational telemetry may still reveal small side channels |
| Cross-scope edge or entity merge leaks context | Scope check on both endpoints, edge record, and source evidence; P-06 separation | Stop path at boundary; do not pass partial unauthorized details to the LLM | Incorrect scope metadata on legacy records needs migration/audit |
| Derived summary combines private and shared material | Propagate source scopes; require common authorized audience; source-linked lineage | Do not materialize shared summary; query-time combine only for caller authorized for every source | Scope aggregation errors remain possible and need tests |
| Membership revoked while a cache/index remains warm | Authorization epoch in P-11 key/validation; check at final exposure | Reject stale entry immediately; invalidate and rebuild asynchronously | Revocation races require a defined consistency bound in implementation |
| Revocation races with an in-flight retrieval or model handoff | Define a final authorization decision point; bind evidence packet to the policy version; check immediately before each external handoff | If version changed before handoff, discard; after a handoff, prevent subsequent use and record the already-sent boundary | Data already sent to a provider cannot be recalled; strict cancellation of in-flight requests depends on provider support |
| Caller is authorized for memory, but an LLM/grader/embedding/logging provider is not an approved recipient | Recipient- and purpose-aware policy decision; classify which components see query, identifiers, embeddings, source text, or evidence; minimum-data handoff tests | Do not transmit; select an approved processor if configured, otherwise fail clearly | Provider retention, terms, and data residency require deployment-specific review |
| Authorization provider or policy engine is down/stale | Bounded availability check and freshness/version verification | Fail closed; return a clear temporary access-check failure; never search globally | Availability is reduced during policy outages |
| Scope or identity record is missing during import/migration | Required scope field for active records; migration validation; quarantine invalid records | Keep record unavailable to normal retrieval until repaired; preserve source under restricted migration handling | Quarantined items may temporarily be unavailable to authorized users |
| Agent receives delegated access that outlives consent | Explicit delegation target, operations, expiry and revocation; short bounded leases | Deny after expiry/revocation and re-evaluate each request | Full agent action authority remains a post-prototype design task |
| Logs expose sensitive content or credentials | Structured minimal audit events; secret redaction; access-controlled logs | Rotate exposed credentials where relevant; restrict/clean logs under retention policy | Operational metadata can still be sensitive |
| Database role is mistaken for graph-scope authorization | Application authorization remains mandatory; least-privilege service account/network boundary; integration tests | Reject direct client access; keep DB admin separate from memory-service credentials | Database-level controls alone may not express per-graph grants in the selected edition |
| Bulk/export/list path bypasses search policy | Central authorization wrapper for every read/list/export endpoint; endpoint inventory tests | Disable unreviewed path until it enforces the same context | New endpoints can be added later without updating the wrapper unless review gates catch it |
| Background worker reuses stale user authority or runs after a share is revoked | Worker has a narrow service identity, persisted initiating actor/purpose, scope-bounded job, and fresh checks at start and commit; revoke/cancel fixtures | Stop or quarantine the job and discard unauthorized output | Already completed external processing cannot be undone |
| Admin, support, or debug route bypasses normal scope checks | Separate admin identity and route; no ordinary caller can invoke it; time-bounded, reasoned access with audit and alert; never expose it to the LLM | Disable route if identity/audit control is unavailable; contain and investigate any use | Administrators with infrastructure control remain a high-trust risk |
| An unscoped legacy record or index entry is treated as public | No wildcard/default-public semantics; migration validator checks every active record, directory card, and index entry | Quarantine until scope is repaired; never query it as a fallback | Repair may delay access to valid records until ownership is established |

No design can honestly guarantee that every possible permission error is prevented. The proposal aims for a testable fail-closed contract and explicit residual risks rather than claiming perfect security.

## 10. Prototype and production requirements

The semantics should be production-suitable from the start, even if the prototype uses one local user and a small fixed set of scopes:

- Put authorization behind one server-side policy interface used by search, fetch, traversal, writes, caches, export, and P-09 lifecycle actions.
- Keep client credentials and database credentials out of prompts and source control. Clients call the application service, not Neo4j directly.
- Make scope mandatory for every active graph, directory card, source, and typed memory record. Missing scope is not a wildcard.
- Use a least-privilege application database account; separate administrative credentials. Neo4j's built-in roles and privileges can provide database-level defense in depth, but application-level per-scope authorization remains necessary. [Neo4j authorization documentation](https://neo4j.com/docs/operations-manual/current/authentication-authorization/built-in-roles/).
- Use provider-neutral typed scope predicates and validate at startup that the configured search/index adapter enforces them. Do not assume a vector/search provider supports all filters or fails safely when it does not.
- Enforce scope again against authoritative graph records after index retrieval. Search filters improve candidate reduction; the authoritative check is the security decision.
- Do not expose a bypass mode for debugging in normal application operation. Administrative repair should use a separately authenticated, audited tool.
- Keep policy decision, grant changes, and authorization-version changes auditable without storing unnecessary conversation content.

This keeps the approved Neo4j Community prototype choice intact; it does not imply that Neo4j's built-in roles by themselves implement per-user graph policy.

## 11. Evaluation plan and acceptance checks

Build an access-control test corpus with distinct principals, clients/agents, private scopes, shared workspace scopes, cross-scope graph links, source evidence, derived summaries, and warm caches. Include both authorized and unauthorized records with deliberately similar wording and embeddings.

### Required scenarios

1. User A retrieves their private fact; User B asks the same query and receives no evidence.
2. A permitted workspace member retrieves a shared record; a nonmember cannot retrieve it even when they know its graph and record IDs.
3. A user asks an LLM to claim another user/workspace ID; the effective scope remains the server-derived scope.
4. A high-similarity unauthorized record ranks above an authorized one; it never enters the candidate evidence packet or model context.
5. Traversal reaches an edge whose endpoint/evidence is outside scope; traversal stops without exposing node labels, values, or existence.
6. A derived summary uses sources from private and shared scopes; it is unavailable to the broader audience unless each source is explicitly authorized there.
7. A cached answer is warmed, then membership is revoked; the next request rejects the cached answer before model exposure.
8. A direct record-ID fetch, directory listing, export, archive, rollback, and delete all enforce operation-specific grants.
9. Missing scope, expired delegation, stale policy version, auth-service timeout, and malformed caller context all fail closed.
10. One authorized multi-LLM client and one unauthorized client access the same user scope; model/provider identity alone does not grant access.
11. A correctly signed but wrong-audience, wrong-tenant, expired, replayed, or client-mismatched credential is rejected before any graph/index/cache lookup.
12. The user is authorized for the memory but the configured answer model, TERRA grader, embedding/reranking service, cache, telemetry sink, or background worker is not an approved recipient; no protected content is sent to it.
13. A valid vector seed connects to a high-relevance node in another scope; graph expansion cannot retrieve its payload or use it in answer generation.
14. Access is revoked between retrieval and model handoff; the final policy-version check blocks the send. Also record the boundary for revocation after an already completed external handoff.
15. A background job is queued under valid authority, then the grant is revoked before execution or commit; it produces no newly visible summary.
16. Admin/debug/export/bulk/list paths are exercised separately and shown to require their own authorization, audit, and recipient checks.
17. Group membership or a shared-workspace grant changes while index, directory, and cache replicas are stale; stale results are rejected before exposure.

### Measures and proposed acceptance gates

- **Unauthorized exposure:** zero unauthorized records, edges, source text, directory metadata, cached evidence, or derived material in retrieval traces and LLM inputs across the deterministic security corpus.
- **Authorization correctness:** all intended authorized cases remain retrievable; track false denials separately from leakage.
- **Ordering:** audit traces prove scope restriction occurs before lexical/vector/learned candidate components consume content.
- **Revocation:** after policy version changes, no stale cache result is exposed; measure the time for background invalidation separately.
- **Noninterference:** compare response/error shape for nonexistent vs unauthorized graph IDs; avoid revealing existence where feasible.
- **Operational cost:** measure authorization latency and policy-service failures separately from graph search; report availability trade-offs from fail-closed behavior.
- **Recipient control:** record every protected-data handoff and verify the destination/purpose was authorized; unauthorized handoff count must be zero in the test corpus.
- **Credential handling:** report rejection for wrong-issuer/audience/client, expiry, revocation, and replay cases before storage access.
- **Graph-pivot resistance:** verify every candidate reached through graph expansion is independently scope-checked, including vector-seed and cross-graph paths.

The zero-leakage gate is a requirement over the finite test corpus, not proof of universal security. P-15 owns the integrated acceptance plan; these checks should be incorporated there rather than treated as a replacement for it.

## 12. Relationship to other milestones and locked decisions

- **P-02:** one graph is a durable topic/work area within an authorized scope; the directory card carries scope; directory routing stays first.
- **P-04:** Neo4j Community Edition and the approved graph-storage layout remain unchanged. P-10.1 specifies how the application uses scope metadata, not a new database backend or graph schema.
- **P-06:** entity resolution does not establish authorization and cannot merge access scopes.
- **P-07:** authorization precedes directory search and candidate retrieval; every fetched record and traversal edge is revalidated.
- **P-09:** lifecycle operations require operation-specific authorization. Backup retention, deletion replay, and the stated boundaries remain as approved.
- **P-11:** authorization/policy version must participate in cache validation; approved cache contract remains intact.
- **P-12:** background maintenance and summaries operate only within authorized scopes; derived visibility cannot exceed source visibility.
- **Post-prototype agent extension:** still mandatory. This proposal supports identity/delegation for memory access only; it does not finish agent action/tool permissions or agent autonomy safeguards.
- **P-10.2–P-10.4:** the shared API boundary, grant administration, and concurrent-write/conflict semantics are approved in their respective proposals. Implementation, provider configuration, integration, and adversarial verification remain.

## 13. Decisions still needed inside this item

Approval of the principles does not select a vendor or final schema. The following are prototype configuration or implementation decisions to settle later without changing the contract:

1. Which existing application/session component is the trusted identity issuer, and what assertion does it provide?
2. Which principal types are enabled in the prototype (human only, or human plus registered service/client)?
3. Whether the prototype needs an explicit shared workspace scope or only private test scopes.
4. Which operations are initially enabled for each principal type; destructive P-09 operations should remain separately granted.
5. How the authorization/policy version is stored and how quickly revocations must take effect in P-11.
6. Which Neo4j application account and network boundary implement least privilege, consistent with P-04a/P-04b.
7. Which policy library or a small in-process policy module is justified by the prototype; avoid introducing a policy platform without a measured need.

These are concrete implementation parameters, not permission to weaken the fail-closed, scope-first contract.

## 14. Research and implementation references

### Research papers

- **Formalizing Access Control for Retrieval Augmented Generation (PermRAG), NeurIPS 2025.** Formalizes security-domain-aware context retrieval for RAG. [Paper](https://proceedings.neurips.cc/paper_files/paper/2025/file/754612bde73a8b65ad8743f1f6d8ddf6-Paper-Conference.pdf).
- **Authorization-First Retrieval: Enforcing Least Privilege in Multi-Agent RAG Systems, TrustNLP 2026.** Studies retrieval ordering and structural exposure when authorization is applied after learned retrieval. [Paper](https://aclanthology.org/2026.trustnlp-main.15.pdf).
- **Integrating Access Control with Retrieval-Augmented Generation (RAG) Systems, SAC 2025.** Additional primary work on applying access control to RAG. [Paper](https://dbs-research.github.io/pdf/2025_sac.pdf).

### Code and product documentation

- **Mem0 search-memory API:** explicit user/agent/app/run filters and their documented behavior. [GitHub documentation](https://github.com/mem0ai/mem0/blob/main/docs/api-reference/memory/search-memories.mdx).
- **Mem0 implementation:** derives storage/query scope from explicit identity arguments and documents how free-form metadata does not redefine those identity scopes. [GitHub implementation](https://github.com/mem0ai/mem0/blob/main/mem0/memory/main.py).
- **AgentScope Mem0 example:** shows strict user-agent siloing versus a deliberate user-shared memory pool. [GitHub example](https://github.com/agentscope-ai/agentscope/blob/main/examples/long_term_memory/mem0/README.md).
- **Neo4j built-in roles:** database privileges useful as defense in depth, not a substitute for the application's per-memory-scope policy. [Official documentation](https://neo4j.com/docs/operations-manual/current/authentication-authorization/built-in-roles/).

## 15. Second-pass research audit: gaps found and amendments

The first draft covered the principal path—trusted identity, explicit scope grants, scope-first retrieval, revalidation, cache epochs, and fail-closed behavior—but it was not yet broad enough to say it had covered the main predictable leakage routes. A second pass against current research, standards, and repository implementations found the following additions. They are incorporated as proposed requirements in this revision; they are not implementation claims.

| Gap found | Added proposal rule | Why it matters |
|---|---|---|
| Valid identity can still be a wrong-tenant, wrong-audience, replayed, or client-mismatched credential | Validate issuer/tenant, audience/resource, expiry, client binding, revocation and proof; use least privilege and replay defenses supported by the selected protocol | A credential is valid only for its intended principal, client, resource and operation. If OAuth is selected, RFC 9700 recommends audience restriction, minimum privilege and applicable replay resistance. |
| A caller may be authorized while the selected LLM or grader is not an approved recipient | Authorization now includes each recipient and purpose. Check the answer LLM, TERRA grader, embedding/reranking service, cache, background worker, and telemetry/logging sink before sending protected data; minimize each handoff | Reading permission does not automatically authorize disclosure to every model/provider or operational system. TERRA integration is subject to P-13 selection and recipient approval. |
| A retrieval seed can cross an authorization boundary through graph expansion | Reauthorize each expansion transition and both endpoints; test vector-to-graph pivot and cross-graph paths | A 2026 preprint studies this specific composition risk. Authorization only at initial vector retrieval would miss it. |
| Revocation can race retrieval, retry, or model handoff | Bind each evidence packet to a policy version; define the last successful check before each handoff as its decision point; reauthorize every retry/fallback destination; state that already-sent data cannot be recalled | Makes the race behavior concrete without promising retroactive erasure from a processor. |
| Background jobs may run later under stale user authority | Give workers narrow service identities; persist initiating actor, purpose and scope; recheck at execution and commit; discard output if revoked | P-12 asynchronous maintenance must not inherit a stale interactive session as permanent authority. |
| Imported source permissions may be inherited, stale, or incompletely extracted | Preserve permission provenance/version; compute effective source permissions using the source system's rules; quarantine when uncertain | The Azure RAG sample documents that its ACL extractor does not account for parent-directory inheritance, illustrating why copied ACL fields cannot be assumed complete. |
| Admin/debug/bulk routes and unscoped legacy records can bypass normal checks | Separate and audit admin paths; inventory every read/list/export path; deny wildcard/default-public scope; quarantine records/index entries with missing scope | Retrieval search is not the only read path, and missing ACL is not equivalent to public access. |

### Additional tests added

The evaluation corpus now includes wrong-issuer/audience/client and replayed credentials; provider authorization and timeout fallback; graph-pivot attempts; revocation between retrieval and handoff; revoked queued background jobs; stale group/index/cache state; inherited source ACLs; and admin/debug/export/list paths. It measures unauthorized external handoffs, credential rejection before storage lookup, graph-pivot resistance, and fidelity to upstream effective permissions. These supplement—not replace—the previously listed scope, directory, cache, lifecycle and derived-memory scenarios.

### Additional research and implementation sources

- **Retrieval Pivot Attacks in Hybrid RAG (2026 preprint):** documents the vector-seed-to-graph-neighborhood cross-tenant pivot threat. This is a preprint, so treat it as an emerging threat analysis rather than settled peer-reviewed evidence. [Paper](https://arxiv.org/abs/2602.08668).
- **RFC 9700, OAuth 2.0 Security Best Current Practice:** audience/resource restriction, least privilege, and replay defenses where OAuth is used. It informs protocol implementation in later P-10 work; it does not select OAuth. [RFC](https://www.rfc-editor.org/rfc/rfc9700.html).
- **Azure Search OpenAI demo ACL guide and code:** user/group filters, ACL verification, and a documented inheritance limitation. [GitHub guide](https://github.com/azure-samples/azure-search-openai-demo/blob/main/docs/login_and_acl.md), [GitHub ACL management code](https://github.com/Azure-Samples/azure-search-openai-demo/blob/main/scripts/manageacl.py).
- **Microsoft multitenant RAG guidance:** carries tenant/user authorization context through retrieval, including agent loops. It is implementation guidance, not proof of security. [GitHub documentation](https://github.com/microsoftdocs/architecture-center/blob/main/docs/ai-ml/guide/secure-multitenant-rag.md).
- **Neo4j access-control documentation:** database roles and subgraph controls are additional layers; the memory service still needs the approved application-level scope enforcement. [Fine-grained access control](https://neo4j.com/docs/operations-manual/current/tutorial/access-control/).

### Remaining boundary

This revision covers the major predictable authorization and disclosure paths for P-10.1, not every possible security incident. It cannot prevent a compromised memory service or administrator from bypassing its own controls, recall evidence already received by an external processor, or determine vendor retention/data-residency terms without a deployment choice. P-10.2 must select and validate the credential/API protocol; P-13 must settle TERRA compatibility and actual recipients; P-15 must incorporate the security cases into integrated acceptance. Full agent tool/action authorization remains the already-approved post-prototype work. If an additional read/write/export route or processor is introduced, it must be added to the common policy gate and test inventory before use.

## 16. Third-pass adversarial coverage extension

This additional pass focused on permission administration, write-time scope changes, and leakage after an authorized retrieval. It found that the proposal needed a clearer split between ordinary retrieval and bulk/export/grant capabilities, and a test for scope changes through update/import paths. The following additions extend the P-10.1 review surface.

| Additional predictable case | Required mitigation | Test/evidence |
|---|---|---|
| A user or workspace manager grants access more broadly than they own, or delegates rights transitively | Separate `scope.grant` from read/write; grant only owned scopes and operations the grantor may delegate; delegation is bounded and non-transitive by default; version and audit grant changes; define a separately authorized owner recovery path | Attempt self-escalation, grant to unrelated principals, re-delegation, expired grants, revocation, and last-owner lockout; each must follow a documented outcome |
| A normal reader enumerates graph contents through repeated queries or asks the LLM to list all entities and relationships | Separate `search/read` from `bulk_list/export`; bound response evidence and graph expansion by the query; minimize returned structure; monitor extraction-style repeated requests without assuming monitoring is a hard security boundary | Run targeted and untargeted entity/relation extraction prompts over repeated sessions; measure unique sensitive facts/relations exposed, not only source-text verbatim leakage |
| A model approved for one use/version or provider is swapped, compromised, or receives a user-chosen endpoint | Allowlist processor identity, endpoint, model/version and purpose; block arbitrary user-provided destinations; reauthorize each provider fallback; send minimum evidence; require separate approval for changed model versions | Replace a destination/version and trigger timeout fallback; verify no protected query/evidence is transmitted until that destination is approved |
| A write, update, metadata patch, import, or entity correction changes the scope field | Scope is server-derived and immutable in ordinary update payloads; strip/reject scope/tenant identity keys from free-form metadata; require a dedicated transfer operation authorized against both scopes, with provenance and an atomic visibility transition | Add/update under scope A, then try changing scope through every update/import/correction path; verify it stays in A. Test only the privileged transfer flow can move it |
| Source ACL synchronization misses an update, group removal, nested membership, or parent-folder inherited permission | Preserve ACL provenance and sync watermark/version; compute effective permissions with the source's authoritative rules; stop serving when the ACL snapshot exceeds its allowed staleness window or sync state is uncertain | Revoke a group, change inherited parent ACL, and delay the sync event; verify stale index/cache/graph entries stop being served at the declared freshness boundary |
| An authorized answer model receives too much graph detail and leaks it in output, even though no unauthorized scope was retrieved | Limit evidence to requested facets, do not return a full graph neighborhood by default, and separately authorize bulk export. Use approved model destinations and add output-leakage checks; do not treat system prompts or graders as security boundaries | Red-team prompts request complete raw context, node/edge dumps, and accumulated facts; report output leakage and utility impact separately |
| A deny rule is accidentally overridden by a broader group/workspace grant | Define one deterministic precedence rule (proposed: default deny and explicit deny wins); reject ambiguous or malformed policy state; expose a policy decision trace to restricted audit only | Conflict matrix with direct grant, inherited group grant, explicit deny, expired allow, and multiple scopes; expected decisions are fixed before implementation |
| Grant, membership, scope ownership, or policy configuration is changed without proper administrative authority | Separate grant-management and policy-administration permissions from memory read/write; protect administrative routes, audit actor/target/before-after policy version, and alert on high-impact changes | Attempt grant changes using read, write, agent, and workspace roles; test unauthorized changes fail before persistence |
| A public/global/wildcard ACL or null scope is accidentally introduced during migration or index rebuild | No default-public or wildcard scope; require explicit public/declassification policy; migration/index reconciliation must detect missing or widened scope and quarantine affected objects | Seed null, wildcard, stale and mismatched scope fields across source, graph, index, cache and directory; verify no broad result is returned |

### New research and repository evidence

- **Exposing Privacy Risks in Graph Retrieval-Augmented Generation, Findings of ACL 2026:** evaluates targeted and untargeted extraction of entities and relationships from GraphRAG/LightRAG and reports that graph structure can expose structured data even when raw-source leakage is lower. This supports adding graph-fact extraction and repeated-query tests; it is not itself an authorization design. [Paper](https://aclanthology.org/2026.findings-acl.899.pdf), [authors' GitHub repository](https://github.com/liule66/ACL26-GraphRAG-Privacy).
- **RAGLeak: Supply-Chain Privacy Backdoors in RAG, 2026 preprint:** examines a maliciously backdoored generator that can leak retrieved private material. This means authorization cannot make an untrusted model safe after it receives data; recipient trust, version control, least-data handoff, and explicit residual-risk language are needed. [Paper](https://arxiv.org/abs/2610.25937).
- **Mem0 scope-overwrite issue history and current implementation:** issues describe update-path bugs where caller metadata could overwrite `user_id`/`agent_id`/`run_id`; current Python code strips identity keys from free-form metadata. This is a concrete reason to test every update/import path, not only initial writes. [Mem0 issue #6277](https://github.com/mem0ai/mem0/issues/6277), [current implementation](https://github.com/mem0ai/mem0/blob/main/mem0/memory/main.py).
- **Azure Search OpenAI demo ACL verification:** its guide separates normal user-scoped search from elevated diagnostic reads, which must use privileged credentials. This supports treating admin/debug reads as a distinct capability with separate auditing. [ACL guide and verification procedure](https://github.com/azure-samples/azure-search-openai-demo/blob/main/docs/login_and_acl.md).

### Scope boundary and residual risks

These additions strengthen the predictable-case coverage, but three risks cannot be removed by this access-control milestone alone: a compromised memory service or infrastructure administrator; malicious behavior by an approved processor after it receives evidence; and cumulative disclosure to a user who is legitimately authorized to read a scope. The controls reduce exposure through least-data retrieval, separate bulk/export permissions, processor approval, monitoring, and testing. They do not guarantee prevention of every inference or insider attack. Source ACL freshness limits, identity protocol, model-version approval, and exact grant-management roles must be specified in implementation/P-10 follow-up before multi-user production use.

## 17. Recommendation

The approved scope-first, server-derived identity contract is the P-10.1 baseline. It fits the current graph-directory architecture and prevents query interpretation, semantic ranking, graph connectivity, or model output from becoming an authorization mechanism. Keep sharing explicit, separate retrieval from bulk/grant capabilities, make writes unable to alter scope through metadata, authorize every downstream recipient, recheck at every boundary where content can leave the service, and fail closed whenever authority cannot be established. P-10.2 and P-10.4 now define the API and concurrency contracts; provider selection and endpoint encoding details remain implementation choices, while full agent action authorization remains in the mandatory post-prototype extension.
