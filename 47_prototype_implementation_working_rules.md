# Prototype Implementation Working Rules

**Status:** Standing rules supplied by the user on 2026-12-02. Apply to the implementation plan and all prototype work. The user may add more rules later; append them here without silently weakening earlier rules.

## 1. Small, reviewable modules

Divide implementation into small, understandable modules. Each module must state its purpose, inputs, outputs, dependencies, files changed, and completion conditions before coding begins. Prefer a vertical slice that can be reviewed and exercised end to end over a large batch of disconnected code.

## 2. Check each module before proceeding

When a module is implemented, run the checks agreed for that module before starting the next dependent module. Checks must establish both that the feature behaves correctly and that it still follows the approved architecture and interfaces with neighboring components. Include failure and recovery cases where the relevant proposal requires them. Do not report a module complete while a required check is failing or unrun; record the exact failure and repair it before proceeding.

## 3. Clear design choices and clean implementation

Before coding, explain the intended behavior and important choices in plain language. When multiple implementation approaches are available, prefer the simplest clean approach that meets the approved requirements. If a more complex option could materially improve results, system quality, or create a defensible research contribution, explain its evidence, cost, risks, and test plan and discuss it with the user before implementing that option. Do not silently choose a novelty-seeking design.

## 4. No quality reductions to meet the schedule

The approximate three-day schedule is a planning constraint, not permission to lower implementation, security, correctness, documentation, or evaluation quality. If the schedule is too short for the approved scope, report the conflict and propose a smaller, explicit prototype scope or sequence for the user to review. Never quietly omit checks or weaken a requirement to finish faster.

## 5. Plain, complete progress reports

After each implementation module, give a report in simple, normal English that states:

- what was implemented and why;
- which files were created, changed, moved, or removed;
- how the implementation works at a level the user can follow;
- which checks were run and their actual results;
- failures, incomplete items, trade-offs, risks, and any difference from the plan;
- what the next module depends on.

Do not hide failed checks, uncertainty, removed files, or deviations. Avoid technical terms when a plain explanation is accurate; define a necessary technical term when first used.

## 6. Reviewable, research-ready repository structure

Keep source code, specifications, diagrams, data, experiment configurations, results, and archival material in a clear, predictable structure suitable for research reviewers. Use consistent names and keep one clearly marked current version of each governing artifact. Every result must be traceable to its code/configuration/data versions. Do not leave temporary files, credentials, caches, database files, compiled artifacts, or duplicate stale “current” documents in the active project tree.

## 7. Canonical GitHub repository and change history

The user designates [`Graph-Based-AI-Runtime-Memory-Management-System`](https://github.com/zaforsaadik7/Graph-Based-AI-Runtime-Memory-Management-System) as the canonical project repository. Keep the current, reviewable project files there, commit coherent completed modules with clear messages, and push regularly so the repository reflects the actual approved state. Review the diff and repository state before each commit/push. Do not publish secrets, local databases, private source data, unreviewed results, or files that do not belong in the research project. If the local workspace is not the repository checkout, establish a safe, clearly identified checkout/workflow before treating local files as canonical.

**Workspace finding at rule capture:** At the time these rules were first recorded, `F:\AI Memory Managemnet` was not a Git repository and the named remote had no visible branch. This was resolved on 2026-12-02: the workspace was initialized on `main`, connected to `origin`, and the baseline was pushed. See the repository bootstrap record in Section 11. Verify the current branch and remote before each implementation session rather than assuming the checkout is unchanged.

## 8. Prevent old work from contaminating current work

Historical, superseded, or unrelated work must never look like the active design or implementation. If it is still needed for audit/history, store it in an unmistakably named archive separate from the active project and mark it historical/superseded with a reason and date. If it is not needed, remove it from the active repository after confirming its status and dependencies. Do not keep old code or results merely because they might someday be useful.

For this project specifically:

- The current graph-memory architecture and its approved proposals control implementation.
- The old `pilot/` artifacts and `archive_excluded/legacy_crackgraph/` material are not the new prototype and must not be used as its code, data, baseline, or evidence. The current workspace still contains historical pilot logs/caches/bytecode and archived CrackGraph documents; the user must be able to distinguish these clearly from current work.
- Pilot 1 did not evaluate graph traversal. Do not describe it as evidence that the current architecture works.
- The judicial-dataset/runtime direction is superseded; the system is conversation-driven and domain-general. Public datasets belong to research evaluation only.
- Before committing to the canonical repository, decide which historical items are required for audit and move/remove them under this rule. Do not accidentally publish pilot caches or unrelated artifacts.

## 9. Three-day prototype objective and paper boundary

The prototype is being built for university coursework with the goal of demonstrating a credible, carefully evaluated conference-level research contribution. This near-term deliverable is distinct from the longer-term goal of submitting a high-quality paper to a Q1 journal. Do not claim the prototype completes the broader research, establishes novelty, guarantees publication, or validates production-scale performance.

The plan must identify the smallest coherent implementation that can still test the approved research question with quality-preserving checks. It must state what is implemented, what is measured, what is only a design, and what is deferred. Public benchmarks and the approved P-15 protocol determine evaluation; a small synthetic regression corpus alone is not publication evidence.

## 10. Rule updates

When the user adds a rule, append it with the date and preserve its scope. If a new rule conflicts with an earlier one, identify the conflict and ask which should control before acting on the conflicting part. The latest explicit user instruction controls within its stated scope.

## 11. Repository bootstrap record

On 2026-12-02, the user confirmed the GitHub repository URL and asked to connect this workspace. The repository page was empty and had no visible branch references at the time of inspection. The workspace was initialized on `main` and configured with that URL as `origin`. The initial repository set is limited to current architecture/planning documents, the approved synthetic corpus, and the current architecture diagram source/export. Local pilot artifacts, CrackGraph, benchmark data whose redistribution terms are not reviewed, older architecture exports, and generated build clutter are excluded by `.gitignore`.

During bootstrap, the P-05 proposal header was synchronized with the recorded approval of P-05.1/.2/.3, the P-04a deployment header was synchronized with its recorded approval, and the PDF index was corrected so the older proposal export is not labeled current. These are status/index corrections only; they do not change accepted architecture semantics. The audit manifest remains the frozen phase-closure baseline described in the root README, not a live inventory of the new Git repository.

## 12. Status and cross-document consistency gate

Treat stale completion/status wording as a correctness defect, because it can make superseded or incomplete work look current. Before reporting or committing a module:

1. Read the module's governing plan, approved architecture references, and latest completion report; establish the module's actual state from the code, checks, and Git history.
2. Update every active document that states the affected status in the same change set, including the implementation plan, module report, and repository README when applicable. Do not leave one document saying a task is complete while another says it is upcoming or pending.
3. Search the active repository for the module ID and stale status phrases (such as “may begin,” “next,” “pending,” or “in progress”) and inspect each match in context. Distinguish historical audit records from active status; do not rewrite history just to make old wording appear current.
4. Review the full diff and staged file list, run the relevant checks, and verify the resulting status in the branch before committing or reporting completion. If the authoritative status is uncertain, stop and state the conflict instead of guessing.

The M1–M2 audit on 2026-12-02 found a stale M1 sentence that said M2 could begin after M2 was already complete. This gate was added in response. It reduces the chance of recurrence but is a required process check, not a guarantee that mistakes are impossible.

## 13. Review the module plan before implementation

Before implementing any new module or a substantial corrective change to a completed module, prepare a plain-English implementation-plan report and give it to the user to review. The report must cover:

1. The module goal, boundaries, dependencies, and the approved architecture/proposal requirements it must satisfy.
2. Research and implementation choices, including relevant papers, official documentation, and GitHub projects when the question benefits from them; distinguish adopted ideas from comparisons.
3. The files expected to change and the order of work.
4. The tests to run, representative inputs for each test family, where those inputs pass through the code, expected outputs, and pass/fail conditions.
5. Foreseeable failure cases, recovery or mitigation steps, cross-module consistency checks, and anything explicitly deferred.

Do not begin implementation until the user has reviewed the report, discussed any choices, and explicitly approved the plan for that module. If implementation reveals a material unplanned choice or a conflict with an approved document, stop that dependent work, explain the evidence, update the plan, and obtain approval before continuing. Approval of one module plan does not silently approve scope changes or a different research contribution.

This rule was added on 2026-12-03 after M4 implementation began without the required pre-implementation plan report. The user later reviewed and approved the M4 remediation plan; the final M4 audit and closeout are recorded separately.

## 14. Final module audit and repository cleanup gate

Before moving from one module to the next, perform a final closeout check against that module's approved plan, architecture requirements, research decisions, implementation, tests, and neighboring-module boundaries. Resolve ordinary defects and documentation inconsistencies within the user's authorization; report any material design change or potentially destructive action before proceeding. Confirm the checks ran and record their actual results.

After required fixes, inspect tracked, untracked, and ignored files for redundant code, generated outputs, stale duplicate versions, caches, or results that do not belong in the canonical project. Keep one clearly identified current version of each active artifact. Remove clearly disposable generated clutter and clearly superseded material from the active repository. Preserve necessary decision history and audit evidence in their designated records. Do not delete an ambiguous file, user data, credentials, or a potentially needed result without first explaining the uncertainty and asking the user.

This gate was added on 2026-12-03 at the user's request. Apply it before every future module transition; it supplements, and does not replace, the per-module tests and status/cross-document consistency gate above.
