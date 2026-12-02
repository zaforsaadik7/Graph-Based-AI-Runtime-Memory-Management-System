# P-10.3 Proposal: Memory-Scope Sharing, Grant Administration, Ownership Transfer, and Recovery

**Status:** User approved 2026-11-30; implementation and integrated security checks remain  
**Parent milestone:** P-10, shared API, access scopes, and concurrency  
**Depends on:** Approved P-10.1 caller identity/effective-scope contract and P-10.2 shared API/authentication contract  
**This item covers:** how users and authorized administrators create, inspect, change, revoke, transfer, and recover memory-scope access.  
**Out of scope:** changing P-10.1's access model, record-level sharing in the prototype, concurrent-write conflict behavior (P-10.4), identity-provider selection, or implementation.

## 1. Approval record

Review whether the system should administer sharing through a provider-neutral grant service with these properties:

1. Every memory scope has one authoritative owner and starts private.
2. A grant names the stable principal, the scope, the exact allowed operations, the grantor, and its lifecycle state; it is not inferred from graph links, names, or model output.
3. A small set of role presets is only a convenient way to assign operation capabilities. Authorization still checks each operation, scope, client/delegation, purpose, and recipient under P-10.1.
4. Sharing administration is available through a separately protected application/API flow, not ordinary model-facing MCP tools.
5. Revocation invalidates access at the authorization boundary immediately and triggers cache/index/derived-artifact cleanup under P-11/P-12. It does not itself delete data under P-09.
6. Ownership transfer requires the current owner's authorization and the recipient's acceptance. Recovery when the owner is unavailable uses a separately controlled, auditable break-glass process.

This proposal recommends an application-owned grant ledger and policy interface that can later use a dedicated authorization service if justified. It does **not** select OpenFGA, a database schema, identity provider, or deployment product.

## 2. Recommendation in brief

Keep authorization grants separate from the semantic memory graph. Represent each grant as a typed, versioned relationship between a stable principal and a memory scope, with an explicit set of capabilities and optional time/purpose conditions. Use role presets only as named bundles of those capabilities; do not treat a role string as a complete authorization decision.

For the current scope-level sharing design, use direct grants only. Do not allow nested group membership or automatic permission inheritance through graph edges. The prototype's membership model may support a named workspace/group as a scope owner, but membership of a person in that workspace must be explicit and evaluated by the authorization service. Selected-record sharing remains a separate scope with its own grants, as already established in P-10.1.

Grant creation, modification, revocation, and ownership transfer must be authenticated, authorized, audited, and tied to the authorization version/epoch. Revocation takes effect for new reads before asynchronous cache cleanup finishes. Any current retrieval or model handoff must recheck the current authorization epoch immediately before data exposure.

This follows the relationship-based access-control pattern in Zanzibar, where a permission is represented as a relationship between an object and a user/group and consistency across ACL changes matters. OpenFGA demonstrates role-to-permission modeling, immutable model versions, and executable authorization tests. These are reference patterns, not evidence that we must deploy an external authorization engine. [Zanzibar, USENIX ATC 2019](https://www.usenix.org/conference/atc19/presentation/pang), [OpenFGA roles and permissions](https://openfga.dev/docs/modeling/roles-and-permissions), [OpenFGA model testing](https://openfga.dev/docs/modeling/testing).

## 3. Fixed decisions inherited from P-10.1 and P-10.2

- Private by default; missing, invalid, stale, or ambiguous authority fails closed.
- Grants name stable internal principal/client identities, not mutable display names or email strings.
- Access is operation-specific. Reading does not imply writing, exporting, changing grants, or deleting.
- Ordinary prototype sharing is scope-level. A semantic edge never grants permission to traverse across scopes.
- Delegation is explicit, bounded, and non-transitive. A grantee cannot grant more operations or a broader scope than their own grant allows.
- A data object has one authoritative owning scope. Moving data across scopes requires authority over both scopes and preserves provenance.
- Grant administration, bulk export, audit-log access, and lifecycle operations are separate capabilities.
- Authorization checks and effective scopes are produced by the shared service layer, not by user-provided fields or direct Neo4j queries.
- The REST API and optional MCP adapter share the same authorization service. Ordinary model-facing tools do not expose grant administration.

P-10.3 specifies the administrative semantics for these decisions; it does not reopen them.

## 4. Approved permission model

### 4.1 Grant record

Each active or historical grant should capture at least:

| Field | Meaning |
|---|---|
| `grant_id` | Stable identifier for this grant and its audit history |
| `scope_id` | The one memory scope to which the grant applies |
| `principal_id` | Stable identity-provider issuer/tenant/subject or registered service identity |
| `capabilities` | Explicit allowed operations, such as retrieve, submit/update, manage-members, lifecycle, export, or audit-read |
| `grantor_id` | Principal that created or changed the grant |
| `created_at`, `valid_from`, `expires_at` | Time bounds; expiry is mandatory for temporary external/agent delegation and optional for continuing human workspace membership |
| `status` | Pending acceptance, active, expired, revoked, suspended, or superseded |
| `reason` | Short administrative reason where required; never store conversation content as the reason |
| `policy_version` / `auth_epoch` | Version needed to invalidate stale effective contexts and caches |
| `change_id` | Link to the append-only grant-change audit event |

The grant ledger must preserve revocation and change history needed for audit and recovery. It must not preserve unnecessary source text. Avoid physically erasing grant history when a user is removed; follow applicable retention and privacy decisions separately.

### 4.2 Capability presets

Offer a small, centrally defined set of presets. The preset resolves to capabilities server-side; the API must not trust a client-supplied custom permission list.

| Preset | Example allowed capabilities | Explicitly excluded by default |
|---|---|---|
| **Owner** | Reader + contributor + manage members/grants + request P-09 lifecycle actions + transfer ownership | Global identity administration, direct graph mutation, or bulk export unless separately granted |
| **Reader** | View the authorized directory card, retrieve evidence, and dereference authorized source citations | Submit/update, export, grant changes, lifecycle, ownership transfer |
| **Contributor** | Reader + submit source through approved ingestion/write-admission pipeline | Direct graph mutation, grant changes, bulk export, ownership transfer, deletion outside P-09 |
| **Grant manager** | View/manage membership and grants within the scope, bounded by own delegation; content read is not implied | Source memory content, export, lifecycle, ownership transfer, global administration |
| **Lifecycle manager** | Request only explicitly granted P-09 archive/restore/rollback/delete actions, subject to P-09 confirmation and safeguards | Content read, grant management, export, ownership transfer |
| **Auditor** | Read grant-change/security audit metadata for the assigned scope | Source memory content, graph search, membership changes, or global audit access |

These are presets, not an authorization decision. Owner and manager routes still evaluate the operation, scope, principal, delegation and current state. Bulk export remains a separately granted capability; it is not bundled with Reader.

### 4.3 Role assignment constraints

- A grant manager may grant only capabilities and expiry bounds that are a subset of their own delegated grant. No transitive delegation: a grant made by a delegate cannot itself include grant-management authority unless a separate explicit policy grants that authority.
- Workspace membership does not automatically make every workspace user a reader of every personal scope. A scope must be explicitly owned/shared with that workspace and the membership rule must be explicitly configured.
- No nested workspace/group memberships in the prototype. If a future enterprise use case needs nested groups, model it explicitly and test revocation propagation before enabling it.
- Model/agent identities are distinct from human identities. A human grant does not automatically authorize every agent/application acting for that person; the client's delegated context and recipient checks remain mandatory.
- A denied/expired/revoked grant overrides any stale allow result. Unclear combinations fail closed, as required by P-10.1.
- Email addresses, display names, phone numbers, and other mutable aliases are lookup/contact data only; they are never the principal key. Linking a new identity-provider account to an existing principal requires an authenticated, verified account-linking operation and audit event. A recycled email or a new identity with the same display name does not inherit grants.
- For the prototype, use direct grants to stable human/service principals, plus a direct grant to a stable workspace principal only where the identity provider supplies and the service verifies that workspace's direct membership. Do not infer membership from an email domain, arbitrary client claim, or nested group.
- A scope-level grant covers current and future records in that scope. Before confirmation, show the owner the scope identity, capability preset, recipient, and that future memories will also be visible. Use a separate scope when the intended audience should not see future records.

## 5. Administrative operations and lifecycle

The canonical API may later expose these protected application operations. Exact endpoint names remain for implementation; the optional MCP adapter must not publish them as ordinary model tools.

1. **Create scope:** the trusted service assigns the creator or approved workspace as owner; the scope is private unless a separate explicit share is accepted.
2. **Invite principal:** the owner/grant manager names a specific stable recipient identity and capability preset. An invitation is pending and grants no access until the intended recipient authenticates and accepts it. Do not send source content, sensitive scope titles, or graph summaries in the notification.
3. **Accept invitation:** bind acceptance to the exact recipient principal and invitation nonce. Store only a hash of the high-entropy secret, redact it from logs/analytics, and make acceptance a one-time conditional transition from pending to active. A revoke, expiry, or recipient change that wins the race prevents activation; duplicate acceptance returns the same safe status without creating multiple grants.
4. **Change a grant:** require authorization to manage that scope; validate that the new capabilities are within the grantor's authority; record before/after capability sets and increment the affected authorization epoch atomically with the grant update.
5. **Revoke or suspend:** immediately mark the grant unusable for new operations; bump the scope/principal authorization version; invalidate effective contexts; enqueue cache/index/derived artifact cleanup. Revoke does not delete the underlying memory.
6. **List members and grants:** return only scopes for which the caller has grant-management or audit permission. Do not offer global principal/grant enumeration to ordinary users or models.
7. **Transfer scope ownership:** require current-owner approval and acceptance by the new owner. Commit the owner change as one authorized state transition, preserve scope ID and provenance, recompute/invalidate access, and notify both parties. The old owner loses owner capabilities unless a separate new grant is issued.
8. **Recover an orphaned scope:** use a separate recovery authority, not an undocumented administrator bypass. Verify the organization/account relationship, require two distinct authorized recovery approvers for production-capable recovery, record case/reason, notify affected parties where possible, and grant only the minimum temporary recovery capability. Recovery does not silently reveal source content.
9. **Deprovision a user/client:** consume a trusted identity-provider disable/revocation event or fail closed when identity status is uncertain. Suspend or revoke that principal's grants and agent delegations. Resolve owned scopes through transfer or recovery; do not interpret account deprovisioning as an implicit P-09 data deletion request.
10. **Move records between scopes:** treat as the separate P-10.1 privileged transfer: authorize source and destination, preserve provenance, use P-04d transactional behavior, and ensure no interval of unintended dual access. This is not an ownership-transfer shortcut.
11. **Suspend or reactivate principal:** an identity-wide suspension blocks every grant and delegation for that stable principal through a principal authorization epoch, before per-scope cleanup runs. Reactivation requires a verified identity-provider status and explicit policy; it must not automatically restore grants that were individually revoked or expired while the account was suspended.
12. **Process identity lifecycle updates:** authenticate the configured provisioning source, validate tenant and stable subject/group IDs, apply updates idempotently using a monotonic source version/ETag where available, and reject stale or out-of-order updates that would restore access. Reconcile periodically against the authoritative directory; reconciliation detects drift but does not replace live freshness checks.

### Grant and revocation flow

```mermaid
sequenceDiagram
    actor Owner as Scope owner or grant manager
    participant API as Protected grant API
    participant Policy as P-10.1 policy service
    participant Ledger as Grant ledger
    participant Memory as Retrieval and cache boundaries
    actor Recipient as Invited principal

    Owner->>API: Invite recipient with named capability preset
    API->>Policy: Check actor, scope, and grant-management authority
    Policy-->>API: Allow only within actor's delegated authority
    API->>Ledger: Store pending invitation and audit event
    Recipient->>API: Authenticate and accept invitation
    API->>Policy: Verify invited identity and acceptance
    API->>Ledger: Activate grant and increment authorization epoch
    Memory->>Ledger: Check current grant and epoch before use/exposure
    Owner->>API: Revoke grant
    API->>Ledger: Revoke and increment epoch immediately
    Memory->>Ledger: Reject old-epoch access; purge cached copies asynchronously
```

## 6. Transaction, revocation, and consistency requirements

The grant change itself is a security-sensitive write. Apply the following ordering:

```text
authenticate actor and recipient
  → authorize administration operation on target scope
  → validate invitation/grant/transfer constraints
  → atomically write grant change + audit event + new authorization epoch
  → return only after the committed state is authoritative
  → reject old-epoch requests immediately; clean caches and derived copies asynchronously
```

- A successful revocation response means new authorization checks reject the revoked grant. If the authorization store cannot confirm the current epoch, private-memory access fails closed.
- Treat `revoked` as terminal; a later restoration of access creates a new grant ID. `suspended` is reversible only through a named, audited reactivation operation. `expired` is terminal. Do not let a generic status patch reactivate a revoked/expired grant.
- Any in-flight retrieval must check the current epoch before passing evidence to the answer model, TERRA grader, embedding/reranking service, or another external recipient. If access changed before that handoff, discard the packet.
- Log a monotonic change/version identifier. Do not rely only on wall-clock timestamps to order revocation against a content update or model handoff.
- Update the grant state, audit event, and epoch using P-04d-style atomicity/outbox principles where they share a transactional boundary. If they cannot be committed together, use a durable outbox and make the API response indicate that the change is not yet effective until the authoritative policy state confirms it.
- Require a version/ETag precondition on grant edits, ownership changes, and recovery completion. If the scope or grant changed after the administrator read it, reject with a conflict and require a fresh read; never use silent last-write-wins. The approved P-10.4 proposal defines the wider concurrent-write protocol.
- Make invitation acceptance, revocation, expiry, and recipient changes mutually exclusive conditional transitions on the invitation/grant version. A terminal state cannot be replaced by delayed acceptance. Every invitation mutation is idempotent and audited.
- Version role presets. Existing grants retain their resolved capability set and policy version; changing a preset cannot silently add privileges. A migration that changes active grants requires an approved before/after capability diff, epoch bump, and rollback plan.
- Treat identity-provider provisioning updates as potentially duplicated, delayed, or out of order. A delayed membership-add event must not overwrite a later removal/suspension; require monotonic source versions or verify against the current authoritative directory before granting access.
- The authorization check used after a revocation must request the chosen engine's strongest supported consistency for that boundary, or independently verify the current application auth epoch. Do not assume a policy engine's optional decision cache is instantly invalidated: OpenFGA documents that cached checks can lag tuple updates unless a stronger-consistency option bypasses that cache. [OpenFGA query consistency options](https://openfga.dev/blog/query-consistency-options-announcement).
- P-11 handles cache invalidation mechanics; P-12 handles background summaries. Their stale copies must become unreadable immediately through epoch checks even if asynchronous cleanup is delayed.
- P-04e backup restoration must replay grant/revocation changes after the backup snapshot and must never reduce a principal/scope authorization epoch. If replay state is unavailable or inconsistent, keep affected private scopes inaccessible until reconciliation; restoring data alone must not restore an old allow decision.
- Zanzibar's “new enemy” discussion shows why stale authorization state after a removal can expose content added later. The design implication here is to version permission changes and require access checks at a causally safe point; this proposal does not claim Zanzibar-level global consistency or choose its storage system. [Zanzibar, USENIX ATC 2019](https://www.usenix.org/conference/atc19/presentation/pang).

## 7. Recovery and audit rules

### 7.1 Normal owner loss

If an owner leaves or loses access to their identity provider, do not guess a new owner from email, graph content, recent activity, or a support request alone. Require either a valid owner-authorized transfer or the controlled recovery path. An orphaned scope stays inaccessible to ordinary users until a verified transfer/recovery completes.

### 7.2 Break-glass recovery

- Keep recovery authority separate from ordinary owner, grant-manager, database-admin, and model-service credentials.
- Require two distinct recovery approvers for production-capable ownership takeover; one person cannot request and approve the same case.
- Approvers must be separate named people in distinct authorized recovery roles, not two accounts controlled by one operator. Where possible, verify evidence through an organizational source independent of the requester's email/session.
- Limit recovery access to the named scope, a stated purpose, and a short expiry; default to membership/ownership recovery metadata rather than content read.
- Notify the former owner and current scope members through contacts verified before the recovery request; do not rely only on a new address supplied by the requester. Record delivery attempts, approvals, rejected requests, and resulting grant/owner changes. If independent notice cannot be delivered, require a documented escalation rather than silently treating notice as complete.
- For a non-emergency ownership recovery, use a review/cooling-off period before final transfer so the current owner can contest a mistaken or fraudulent request. Emergency containment may suspend access immediately, but it must not silently transfer ownership or expose content. Exact durations remain a deployment policy decision.
- Sensitive grant changes and ownership transfer require fresh authentication/step-up at the identity provider where supported, especially after a long-lived session. Notify the owner through an already verified channel, not an address introduced in the same change request.
- Never make a hidden permanent “superuser” memory-read grant. If an emergency content-read exception is ever needed, it needs a separate explicit policy and user decision.

### 7.3 Audit event

Record who requested and approved the change, authenticated principal/client, scope, operation, prior/new grant IDs or capability sets, timestamp/version, reason code, outcome, and correlation ID. Do not include source memory text, prompts, access tokens, or unnecessary personal data. Audit access is itself separately authorized. Audit integrity and retention must follow the approved storage/backup plans; this proposal defines required evidence, not a cryptographic append-only implementation.

Protect grant-change audit events from modification by ordinary grant administrators. Separate grant administration from audit retention/read permissions, send security-sensitive events to a separately controlled audit sink, and reconcile grant state against the audit sequence. Tamper-evident signing or hash chaining is a possible implementation control, not a selected architecture component.

## 8. Failure scenarios and mitigations

| Predictable failure | Prevention and detection | Safe response | Residual risk |
|---|---|---|---|
| New scope is accidentally public or shared too broadly | Private default; creation response explicitly shows owner and visibility; automated default-deny test | Keep scope private and reject incomplete creation | Product UI can still mislead the owner |
| Invitation is forwarded or accepted by the wrong account | Bind one-time short-lived invite to stable intended principal; require authenticated acceptance; do not trust email alone | Reject and allow owner to revoke/reissue | Account takeover at identity provider remains possible |
| Grant manager escalates their own privileges | Grantor capability subset check; prohibit self-grant and owner transfer by grant managers; server computes capabilities from preset | Reject without changing grant or epoch; audit attempt | Policy-code defects require adversarial tests |
| A broad role accidentally includes export/delete/admin | Capability-by-capability preset review; explicit separate capabilities; immutable/pinned policy version and change review | Deny operation; revert policy version after review | Future preset changes can cause privilege drift |
| Nested groups or model-generated membership creates accidental access | No nested group inheritance in this contract; ignore model output as authority; only authenticated grant APIs mutate membership | Reject unsupported relationship or fail closed | Future feature additions can reintroduce implicit inheritance |
| Revoked member continues reading via warm cache, directory, index, summary, or in-flight model packet | Atomic auth-epoch increment; recheck at every P-10.1 boundary and final recipient handoff; P-11/P-12 invalidation | Deny old epoch immediately; invalidate and rebuild stale artifacts | Data already delivered cannot be recalled; check/commit race requires implementation testing |
| Owner removes themselves or leaves scope ownerless by mistake | Prohibit owner self-revocation/transfer completion without accepted successor or authorized recovery path | Keep current owner until transfer commits; otherwise leave scope inaccessible to non-owners | Owner may lose external identity access without a prior transfer |
| Ownership transfer is initiated with a guessed recipient or stale invitation | Require current owner and new-owner acceptance; bind both approvals to same scope/version; atomic cutover | Abort on version/state mismatch; preserve prior owner and audit | Compromised owner credentials can authorize a harmful transfer |
| Support/admin account silently reads or takes over a scope | Recovery role isolated, two-person approval, purpose-bound/temporary access, user notification, audit review | Deny incomplete recovery; revoke temporary grants after case | Collusion or compromised recovery operators remain possible |
| Identity provider disables a user but grants remain cached | Treat verified deprovision event as grant suspension/revocation; short policy freshness bound; fail closed when identity state is uncertain | Revoke/suspend principal grants and rotate auth epoch; separately resolve owned scopes | Delayed/missed identity lifecycle events can prolong access unless live status is checked |
| User deletion is confused with deleting memory | Explicitly separate identity deprovision, ownership transfer, access revocation, and P-09 deletion operations | Revoke access first; preserve scope until an authorized data-retention/deletion decision | Legal/organizational retention requirements may need separate policy |
| Grant update succeeds but audit/epoch update fails | Atomic transaction or durable outbox; do not report effective success until authorization state confirms | Fail closed; retry idempotently; reconcile event and grant state | Distributed-store partial failure needs operational reconciliation |
| User guesses scope IDs or enumerates members/grants | Random opaque IDs; authorize before lookup; return non-disclosing errors; no global list endpoint | Generic not-found/denied response and rate-limit | Timing and repeated authorized queries can leak limited metadata |
| A record is moved instead of granting scope access, or vice versa | Separate APIs and confirmation text for share, ownership transfer, and content move; require source+destination authority for move | Reject ambiguous intent; preserve original scope and provenance | UI wording and bulk operation bugs require tests |
| Authorization model/preset is changed and silently alters active grants | Version presets/policy; review and run positive/negative test corpus; pin model version during rollout; shadow-check material changes | Roll back policy version or pause rollout; preserve grant data | Rollback cannot undo information already exposed under a bad policy |
| Audit logs reveal source text or become readable to every scope member | Minimal metadata-only audit event; separate auditor capability; tests inspect log payloads | Remove/rotate exposed secrets; restrict audit access and record incident | Metadata itself can be sensitive and has retention obligations |
| A recycled email, renamed account, or account-linking flow gives a new person an old principal's grants | Key principals by issuer/tenant/stable subject; treat aliases as non-authoritative; require verified, audited account linking and identity-provider proof | Deny link and suspend the disputed identity pending review | Identity-provider subject reuse or compromised linking workflow remains possible |
| A stolen owner session creates grants or transfers a scope | Require step-up/recent authentication for sensitive admin actions; recipient acceptance; verified-channel notices; version preconditions; non-emergency transfer review window | Suspend pending transfer; revoke newly created grants; use recovery process if owner credential is compromised | A fully compromised identity provider or owner device can defeat these checks |
| Invitation secret leaks through logs, analytics, referrer headers, or support tickets | Store only a hash of a high-entropy one-time token; avoid secret in URLs where possible; redact logs; bind to intended principal/scope/capabilities; short expiry | Revoke invitation and issue a new one; audit access to invitation metadata | Recipients may still share screenshots or compromise their own account |
| Grant edit races another admin's revoke/role change | Require `If-Match`/version precondition; serialize or transactionally compare version; revoke wins over stale allow | Return conflict, reload current grant, and require explicit resubmission | Repeated conflicts can delay legitimate administration |
| Authorization cache remains stale after a grant is revoked | Check current auth epoch or request higher-consistency policy reads on revocation-sensitive paths; measure freshness; do not report revocation complete before enforcement confirms | Fail closed, bypass cache, invalidate entries, and reconcile policy state | A partitioned/stale engine may reduce availability; external data already disclosed cannot be recalled |
| Restoring an old backup resurrects a revoked grant or lowers an epoch | Replay post-backup grant events from durable ledger; keep epoch monotonic across restore; P-04e recovery test; quarantine if journal is incomplete | Deny affected private scopes until replay/reconciliation completes | A missing/corrupt change journal can extend outage and requires recovery procedures |
| Expiring grant is still accepted because workers use stale time or cached claims | Check expiry at each operation using trusted server time; bound clock skew; make background workers recheck status at execution and commit | Deny on uncertain clock/status; alert on drift | Clock faults can temporarily reduce availability |
| Identity-provider group membership change is delayed or missing | Use verified membership source and freshness bound; principal/workspace epoch; no email-domain inference; periodic reconciliation as detection, not as sole enforcement | Fail closed when membership freshness exceeds policy; revoke workspace-derived access | IdP events may be delayed or unavailable |
| Bulk removal/deprovision only revokes some of a principal's grants | Principal-wide suspension epoch blocks access immediately; use paged idempotent cleanup and reconcile every related scope | Keep principal blocked until all grants/delegations reconcile | Very large grant sets may take time to clean and audit |
| A recovery request is approved by two accounts controlled by one operator or uses a requester's unverified contact | Separation of duties across named roles; independent organization evidence; notices to existing verified channels; review window for non-emergency cases | Freeze the recovery case; require new independent approvers/evidence | Insider collusion and compromised organizational records remain possible |
| Scope owner intends to share only current memories but grant also exposes future records | State explicitly that scope grants include future records; confirm recipient/preset/scope; use a separate scope for a different future audience | Do not activate until owner confirms the scope and future-sharing effect | Owner may still misunderstand future ingestion behavior |
| Invitation is revoked/expired while acceptance is in progress, or repeated accepts create duplicate grants | Atomic one-time versioned transition; idempotency; terminal states cannot be overwritten | The first valid committed transition wins; later operation receives a conflict and safe status | Distributed-store failure requires reconciliation |
| Identity-provider provisioning sends duplicate, stale, or out-of-order membership updates | Authenticate source; use idempotency and monotonic source version/ETag; use membership epoch; reject stale access-restoring events | Fail closed when freshness/order cannot be proven and reconcile against the authoritative directory | Some identity providers may not expose monotonic versions |
| Invitation leaks scope titles or sensitive facts through email, logs, or analytics | Generic notification; reveal scope details only after recipient authentication/authorization; hash and redact invitation secret | Revoke invite and notify owner; remove leaked metadata where possible | Mail providers and recipient devices remain external disclosure points |
| Owner or grant manager sends abusive or excessive invitations | Apply principal/scope/client quotas, rate limits, cooldowns, and non-revealing target lookup; monitor unusual grant patterns | Throttle or suspend grant-management capability pending review | Legitimate bulk onboarding may need a separately authorized workflow |
| Role-preset change silently expands old grants | Pin preset version and resolved capabilities per grant; require reviewed capability diff and epoch bump for migrations | Stop or roll back migration; old grants keep their prior effective capabilities | A flawed migration may expose data before rollback |
| Grant ledger changes without a matching audit entry, or audit history is edited by an administrator | Separate grant admin from audit control; independent audit sink; sequence reconciliation; protected backups | Fail closed on inconsistent privilege state; investigate and restore from verified history | A privileged infrastructure attacker may compromise both stores |
| Recovery notification cannot reach any previously verified contact | Record delivery attempts; require documented escalation and independent approver review; do not rely on a new requester-supplied contact | Hold non-emergency ownership transfer; emergency response may suspend access only | Owner with no working contact may experience delayed recovery |

This covers the main predictable grant-administration and ownership-lifecycle failures. It cannot guarantee prevention of compromised identity providers, colluding authorized administrators, inaccurate organizational ownership evidence, implementation bugs, or information already disclosed.

## 9. Evaluation and acceptance checks

Add the following to the integrated P-15 security and lifecycle evaluation before multi-user use:

1. A newly created scope is private; no uninvited principal, model, or client can discover its directory card or records.
2. Each capability preset has an explicit allow/deny matrix for every P-10.1 operation, including export, grant changes, lifecycle, and audit access.
3. A grant manager cannot self-elevate, grant a capability they lack, exceed the grant's expiry, create nested delegation, transfer ownership, or modify another scope.
4. Invite links are single-use, expire, and fail when accepted by a different stable identity; changing email/display name does not change principal identity.
5. Revocation takes effect for new retrieval, direct record ID, directory, graph traversal, citation, cache, status, and model-handoff paths before cleanup completes.
6. Revoke/change races with retrieval and ingestion: an old epoch cannot expose content after the defined authorization decision point; tests include cache hits and background workers.
7. Ownership transfer requires current-owner authorization and recipient acceptance; no observer can see an unintended gap or overlap in grants; the old owner loses owner rights at commit unless separately regranted.
8. Recovery cannot be performed by one ordinary admin, a model tool, or the database service account; dual approval, scope/time limitation, notice, and audit are verified.
9. Identity deprovision revokes access and resolves scope ownership without silently deleting memory; P-09 deletion remains a distinct explicit operation.
10. Concurrent grant changes use version checks and idempotency; duplicate retries do not create duplicate members or resurrect revoked grants.
11. Grant-change audit events contain required metadata but no source text, prompts, tokens, or unnecessary personal data; unauthorized audit reads fail.
12. Policy/preset version upgrades are tested on the full authorization corpus and can be rolled back without changing source graph content.
13. REST and MCP callers cannot access grant-management methods unless a separate administrative client/operation capability is explicitly present; ordinary MCP tool discovery omits them.
14. The authorization service outage or stale grant epoch fails closed for private memory and returns a safe temporary failure, never a global/default scope.
15. Recycled email, renamed identities, account linking, issuer/tenant collisions, and provider subject changes never transfer grants without a verified link operation.
16. Simultaneous grant updates with the same expected version produce one valid commit and a conflict for the stale update; no implicit overwrite or grant resurrection occurs.
17. Invitation tokens do not appear in logs/analytics and cannot be redeemed by another principal, reused, or accepted after expiry/revocation.
18. An owner-session takeover scenario cannot silently complete a transfer: step-up, verified notices, recipient acceptance, and the review/cancel path behave as specified.
19. P-04e restore/replay preserves grant revocations and non-decreasing authorization epochs; incomplete replay keeps affected scopes fail-closed.
20. Principal-wide suspension blocks all scopes immediately even while individual grant cleanup is still running; reactivation does not restore revoked/expired grants.
21. Expiry and deprovision decisions remain correct at time-boundary and clock-skew cases, including queued P-12 background work.
22. Recovery requires genuinely distinct approvers, records independent evidence, and cannot grant hidden content-read authority.
23. Invitation acceptance racing with revoke, expiry, or recipient change cannot reactivate a terminal invitation; repeated acceptance is idempotent and cannot create duplicate grants.
24. Scope-sharing confirmation clearly states that the grant covers future as well as current memories; new ingestion is visible only to principals with current scope access.
25. Duplicate, delayed, and out-of-order identity-provider membership updates cannot reinstate a removed or suspended principal; stale membership state fails closed.
26. Role-preset upgrades do not expand active grants without an approved capability diff and authorization-epoch change; rollback restores the previous mapping.
27. Invitation notifications and audit/analytics contain no source text, sensitive scope summary, or raw invitation secret; abusive invitation patterns are rate-limited without disclosing target existence.
28. Grant state reconciles against its separate audit sequence; a missing audit event or unauthorized history edit is detected before restoring grant state from backup.

Acceptance should measure unauthorized grants/reads (target zero in the deterministic corpus), legitimate-user false denials, revocation propagation time, transfer/recovery correctness, audit completeness, and policy-check latency. A finite test pass is not proof of universal security.

## 10. Relationship to other approved decisions and remaining implementation work

- **P-10.1:** preserves server-derived identities, scope-level explicit grants, default-deny, deny-overrides, non-transitive delegation, recipient authorization, and separate ownership transfer.
- **P-10.2:** grant administration uses the protected canonical service layer; it is not an ordinary MCP tool and shares REST/MCP policy logic.
- **P-02/P-07:** directories and graph traversal use the current effective scopes; grant changes affect those boundaries through the authorization epoch.
- **P-04d:** grant mutation/audit/epoch updates need idempotent, durable change handling. This proposal does not select the data-store schema or transaction technology.
- **P-09:** revoking access is not deleting memory; archive, rollback, deletion, backup replay, and future no-store suppression retain their existing semantics.
- **P-11/P-12:** caches and consolidated memories must respect current scope grants and auth epochs; stale copies become unreadable before background cleanup.
- **P-10.4:** simultaneous grant or ownership changes follow the approved concurrency semantics: version checking, safe conflict rejection, scope fencing, and re-evaluation of stale work. Implementation and failure-injection verification remain.
- **Post-prototype agent extension:** this grant model preserves distinct human/client/agent identities and bounded delegation, but full task/tool/action authorization remains the already scheduled post-prototype extension.

### 10.1 Approved P-10.3 decisions and implementation settings

The user approved these concrete defaults. P-10.4 does not reopen them; implementation-specific configuration and verification remain:

| Decision area | Approved P-10.3 default | Why / boundary |
|---|---|---|
| Capability presets | Adopt the six-operation matrix in Section 4.2: grant management is separate from content reading; lifecycle is separately gated by P-09; bulk export is never implied by Owner/Reader/Contributor. | This follows least privilege and the accepted P-10.1 separation between retrieval, export, grant, lifecycle, and audit permissions. The matrix should be tested as explicit allow/deny cases. |
| Workspace membership source | Use a stable workspace principal only when a trusted identity provider/directory supplies a stable workspace ID and direct membership. Accept authenticated SCIM provisioning operations or authoritative directory reads as updates, but apply a bounded freshness check against the configured authority; fail closed when membership state is too stale. If the deployment has no authoritative membership source, issue direct grants to individual principals. No nested groups. | SCIM standardizes provisioning requests; it does not prove that the current membership was freshly read or that SCIM itself is the authority. Do not infer access from email domains or caller-supplied group claims. [RFC 7644](https://www.rfc-editor.org/rfc/rfc7644.html). |
| Recovery approvers | Require two distinct named people: one authorized identity/security administrator and one authorized scope/data steward. The requester cannot approve their own case; neither approver may be the same person using a second account. For personal scopes without an organization and these independent roles, do not offer staff takeover; recover the owner's identity through the identity provider or leave the scope inaccessible. | Separates service identity recovery from organizational content ownership and prevents a single support account from silently taking over memory. |
| Recovery review period | For non-emergency recovery takeover, use a **24-hour proposed cooling-off period** after notices are sent to existing verified contacts; allow a cancellation/contest path. This is a conservative design candidate, not a NIST-mandated duration. If immediate response is needed, suspend access immediately, but do not transfer ownership or expose content during emergency containment. The organization may lengthen the period based on risk. | NIST SP 800-63B-4 requires recovery notifications and notes recovery may involve extended waiting, but does not prescribe a universal ownership-transfer delay. The 24-hour value is our proposed operational default and should be reviewed for the deployment's risk and usability. [NIST SP 800-63B-4](https://pages.nist.gov/800-63-4/sp800-63b.html). |
| Revocation timing | Define the security guarantee as: once the revocation transaction is committed and success returned, every newly authorized operation must deny the revoked grant; any result not checked against the current epoch is unusable. Final model/provider handoff must recheck. If current policy state cannot be confirmed, fail closed. | Physical cache/index/summary deletion can finish asynchronously; it must not keep stale copies readable. Measure p95/p99 propagation/operation latency in P-15 instead of inventing a global millisecond SLA before deployment measurements. OpenFGA's documented optional consistency modes illustrate why the check's freshness must be explicit. [OpenFGA consistency guidance](https://openfga.dev/blog/query-consistency-options-announcement). |
| Grant audit retention | Store minimal grant-change metadata, protect it from ordinary scope reads, and set retention under the project's P-04e retention/privacy policy. Keep revocation/replay data until it is safe to prove no backup can restore the older allow state; then apply the approved retention/deletion rules. | Avoid both unnecessary personal-data retention and loss of the evidence needed to prevent permission resurrection after restore. |

After approval, implementation still must choose the identity provider/directory integration, the actual freshness and latency bounds, the recovery-role administrators, and the legally appropriate audit-retention duration. These configure the approved semantics; they do not change the P-10.3 authorization model.

## 11. Research and implementation references

### Papers and standards

- **Zanzibar: Google's Consistent, Global Authorization System (USENIX ATC 2019):** relationship tuples, explicit permission modeling, and causal consistency to avoid stale ACL decisions after revocation. We use the consistency lesson; this is not a recommendation to build Google's globally distributed system. [USENIX paper](https://www.usenix.org/conference/atc19/presentation/pang).
- **SCIM Protocol, RFC 7644:** standardized identity lifecycle provisioning between domains. Relevant as a possible source of user/client enable/disable events; SCIM does not itself define our memory-scope grants or replace P-10.1 authorization. [RFC 7644](https://www.rfc-editor.org/rfc/rfc7644.html).
- **NIST SP 800-63B-4, Digital Identity Guidelines: Authentication and Authenticator Management:** account recovery should use documented risk-based methods and trigger notifications; waiting times may apply, but the standard does not set a universal delay for transferring ownership of application data. This informs recovery safeguards; the proposal's 24-hour period is a design candidate, not a NIST requirement. [NIST guideline](https://pages.nist.gov/800-63-4/sp800-63b.html).

### Repositories and official implementation documentation

- **OpenFGA:** relationship-based authorization model with role-to-permission mapping, immutable model versions, and explicit model testing. Useful patterns for our provider-neutral grant contract; not selected as a dependency. [Roles and permissions](https://openfga.dev/docs/modeling/roles-and-permissions), [immutable models](https://openfga.dev/docs/getting-started/immutable-models), [model tests](https://openfga.dev/docs/modeling/testing), [sample models on GitHub](https://github.com/openfga/sample-stores).
- **OpenFGA query consistency:** optional cached authorization checks can be stale after relationship updates; stronger consistency can bypass the relevant check cache. This supports our requirement to couple revocation to a current epoch/fresh check rather than promise instant invalidation from an unspecified policy engine. [Documentation announcement](https://openfga.dev/blog/query-consistency-options-announcement).
- **OpenFGA model-testing GitHub Action:** demonstrates making authorization allow/deny cases executable in CI rather than relying only on prose review. [Repository](https://github.com/openfga/action-openfga-test).
- **OpenFGA tuple storage interface:** specifies transactional behavior for concurrent relationship writes, reinforcing version checks and conflict errors rather than last-write-wins. This is implementation behavior to emulate/test, not a reason to adopt OpenFGA. [Source](https://github.com/openfga/openfga/blob/main/pkg/storage/storage.go).
- **Neo4j RBAC documentation:** database roles and privileges are useful defense-in-depth for service/database administrators, but they do not replace application-level per-memory-scope grants. [RBAC documentation](https://neo4j.com/docs/operations-manual/current/authentication-authorization/manage-privileges/).
- **WAVE: A Decentralized Authorization Framework with Transitive Delegation (USENIX Security 2019):** studies controlled transitive delegation in distributed systems. We cite it as related work, while recommending non-transitive scope delegation for this design to keep grant lineage and revocation understandable. [USENIX paper](https://www.usenix.org/system/files/sec19-andersen.pdf).

## 12. Approved P-10.3 contract summary

The approved provider-neutral grant-administration contract uses explicit direct grants attached to memory scopes; a small, versioned set of capability presets; private-by-default creation; recipient-bound invitations; non-transitive bounded delegation; immediate authorization-epoch revocation; separately audited two-person recovery; and dual-consent ownership transfer. Keep authorization records outside the semantic memory graph and keep grant administration out of ordinary model-facing tools. Do not select an external authorization engine until the implementation and workload demonstrate that it is needed.

## 13. Adversarial completeness audit

A third adversarial pass added invitation-accept/revoke races, future-content disclosure from scope sharing, out-of-order provisioning events, invitation metadata leakage and abuse, role-preset privilege drift, and independent audit reconciliation. NIST SP 800-63B-4 supports recovery notifications and prompt action for compromised authenticators; OpenFGA sources illustrate both authorization cache freshness and transactional conflict handling. The design does not assume those products or standards automatically guarantee our grant semantics. [NIST SP 800-63B-4](https://pages.nist.gov/800-63-4/sp800-63b.html), [OpenFGA query consistency](https://openfga.dev/blog/query-consistency-options-announcement), [OpenFGA tuple-write contract](https://github.com/openfga/openfga/blob/main/pkg/storage/storage.go), [SCIM RFC 7644](https://www.rfc-editor.org/rfc/rfc7644.html).

The user approved P-10.3 on 2026-11-30. The amended proposal covers the main predictable grant-administration and ownership-lifecycle scenarios, but it is not a universal security guarantee. Compromised identity providers/devices, colluding recovery operators, incorrect organization records, stale third-party copies, implementation defects, and data already delivered remain risks. P-10.4 now defines concurrent updates at the system level; P-04e, P-11, P-12, and P-15 must verify restore, cache, worker, and integrated behavior. Implementation and deployment-specific configuration remain outstanding.
