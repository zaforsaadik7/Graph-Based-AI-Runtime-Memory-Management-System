# Post-Prototype Requirement: Extend the Memory Architecture for Agents

**Status:** Approved by the user on 2026-11-27 as mandatory deferred work. Do not expand or restart the current prototype for this. Complete the current prototype experiments first, then return to this plan before finalizing the main architecture or making agent-wide capability claims.

## 1. Requirement to preserve

The research direction must ultimately consider memory used by **LLM agents that take actions**, not only conversational assistants that answer questions. The current prototype sequence remains unchanged because significant prototype work has already been completed and should not be discarded. After its experiments, use the results to design and test the additional agent capabilities before revising the main architecture.

This is a deferred design requirement, not a claim that the current prototype supports all agent tasks. Keep the present source envelope, graph directory, graph, Fact/Claim records, Event records, provenance, temporal/version history, and retrieval/grading work as the foundation to evaluate and reuse.

## 2. Suggested extension: add agent-memory layers to the same foundation

Do not create a second unrelated memory architecture. Extend the existing common wrapper and graph with agent-specific record types and retrieval modes when the post-prototype study confirms the need.

Candidate additions to investigate:

1. **Task/episode record:** task goal, agent identity, environment/workspace/version, initial and final state references, and task time span.
2. **Observation record:** what the agent saw from the environment or tools, with exact source/tool output and timestamp.
3. **Action/tool-execution record:** action or tool call, arguments, authority/scope used, observed result, success/failure/partial status, and evidence. An attempted action must remain distinct from a completed state change.
4. **Goal and plan state:** desired outcome, plan steps/dependencies, owner/agent, status transitions, deadlines, blockers, and the event/evidence that justifies each transition.
5. **Procedure/skill candidate:** reusable steps or policy, preconditions, task/context scope, expected intermediate/final results, required tools/versions, known exceptions, safety constraints, evidence episodes, and validation status. Keep this separate from one specific event or one-time plan.
6. **Experience-derived lesson:** a proposed generalization linked to multiple supporting and counterexample episodes. It must remain labeled as derived and should not become an established procedure after a single success.

These are candidate extensions for later research; they are not being added to the current prototype scope now.

## 3. Retrieval and use by an acting agent

The existing graph-directory-first routing remains. An agent query/task would then select retrieval appropriate to its purpose:

- **Question answering:** retrieve source-backed claims, events, and relevant history.
- **Task continuation:** retrieve current goal/plan state, recent task episodes, environment observations, and unresolved blockers.
- **Task execution:** retrieve relevant procedure/skill candidates and prior episodes with similar structure; rank by applicability and evidence rather than only word similarity.
- **Learning from task outcome:** link observations/actions/outcomes and create candidate lessons only after the task ends or a safe background process reviews it.

Retrieved procedure memory must be treated as guidance to inspect and validate. Before acting, the agent must check that current environment state, tools/versions, authority, and safety constraints still match the procedure's applicability conditions. Memory is not permission to perform a consequential action.

## 4. Promotion and safety gates to investigate

After prototype experiments, design the promotion gate for experience→skill/procedure. Candidate rules to test:

- Require source-linked action and outcome evidence; distinguish successful, failed, interrupted, and uncertain runs.
- Avoid promoting one-off success as a universal rule; require repeated support or explicit approval for high-impact procedures.
- Store applicability boundaries, counterexamples, tool/environment versions, and known failure conditions with the procedure.
- Test a proposed skill on held-out or changed tasks before promotion; retain it as a candidate if transfer evidence is weak.
- Keep human/operator confirmation or an independent safety gate for high-impact actions.
- Version and roll back procedures; expire or revalidate them when environment/tool versions or permissions change.
- Protect against malicious or misleading content in task traces; instructions embedded in a webpage, document, or tool output must not silently become trusted memory or override system policy.

The exact policies, thresholds, human review conditions, and action authorization interface remain open for the post-prototype study.

## 5. Research basis for the post-prototype study

- **CoALA — Cognitive Architectures for Language Agents** treats agent design as modular memory, an internal/external action space, and a decision process. This supports adding agent action/experience memory as modules around a shared system rather than assuming conversational fact recall is sufficient. [Paper](https://arxiv.org/abs/2309.02427)
- **EvoMemBench** separates memory scope (in-episode vs cross-episode) from memory content (knowledge-oriented vs execution-oriented), and evaluates retrieval as well as task execution. This gives a research framework for testing the extension without conflating QA memory with reusable skills. [Paper](https://arxiv.org/abs/2605.18421) · [official code](https://github.com/DSAIL-Memory/EvoMemBench)
- **MemoryAgentBench** identifies accurate retrieval, test-time learning, long-range understanding, and selective forgetting as memory-agent competencies. These dimensions can inform the expanded test matrix after the current prototype. [Paper](https://arxiv.org/abs/2507.05257) · [project repository](https://github.com/s010m00n/AgentMemoryBench)
- **AFTER — Managing Procedural Memory in LLM Agents** evaluates transfer of reusable procedures across tasks, roles, and model backbones; it is directly relevant if the architecture claims agent skill reuse. [Paper](https://arxiv.org/abs/2606.23127)
- **Proced-Mem** tests retrieval of structurally similar procedures in text-based and computer environments, including vocabulary/context shift. It can inform the post-prototype procedural retrieval evaluation. [OpenReview paper](https://openreview.net/pdf/4ad6f3f338f9c6b922f8c38ba64163f8f05ee354.pdf) · [project code](https://github.com/qpiai/Proced_mem_bench)
- **DolphinBench** grades whether an agent takes the right action in simulated applications using long-term memory, not merely whether it can repeat stored facts. This can inform integrated action evaluation after the memory prototype is stable. [Paper](https://arxiv.org/abs/2609.24971) · [official repository](https://github.com/mem0ai/dolphinbench)

These sources motivate the future investigation; they do not establish that any one agent-memory taxonomy or benchmark is sufficient for our architecture.

## 6. Post-prototype work sequence

1. Finish the current prototype-readiness decisions and run the approved prototype experiments.
2. Analyze results by memory function and input/query type; record what worked, failed, and remains unknown.
3. Define which agent settings are in scope (for example, tool-using office agents, coding agents, web agents, or embodied agents). Do not claim one design covers every kind of agent without tests.
4. Map candidate task/episode/action/procedure records onto the existing source envelope, typed wrapper, graph, directory, provenance, time, update/extend, ranking, lifecycle, and TERRA/grader contracts.
5. Create agent-specific scenarios and benchmarks, including successful and failed trajectories, cross-task transfer, changed tools/environment, stale instructions, current task continuation, access boundaries, and unsafe/malicious source content.
6. Compare knowledge-only prototype versus agent extensions by ablation; report task success/quality, memory and answer/action grounding, retrieval recall, token/call/latency/cost, safety errors, and update/rollback behavior.
7. Propose changes to the main architecture only after that evidence is reviewed with the user. Preserve the current prototype results and decisions; do not restart from scratch.

## 7. Required guard against forgetting this direction

Before closing the prototype milestone or producing the next main-architecture revision, check this file and the corresponding entry in [`07_prototype_readiness_decision_log.md`](07_prototype_readiness_decision_log.md). The post-prototype agent-extension review is a required follow-up, not an optional idea to drop when the prototype work ends.

