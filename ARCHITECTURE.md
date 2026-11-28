# Lectra AI — Architecture RFC 001

Status: proposed, not implemented. Requirements source: competition PDF, sections 2–6.

## Runtime

Next.js + TypeScript workspace; FastAPI modular monolith; PostgreSQL; Docker Compose. LangGraph optional as orchestration implementation. Production agent uses contest gateway only, model ai-sage/GigaChat3-10B-A1.8B. First probe tools/tool_calls, response_format, context and rate limits; fallback to constrained JSON validated with Pydantic and bounded retries. BM25 first; hybrid embeddings only if permitted. No SQL execution from student uploads.

```mermaid
flowchart TD
  UI[Teacher workspace] --> API[FastAPI / auth]
  API --> A[Agent orchestrator / GigaChat]
  A --> P[Policy and tool registry]
  P --> S[Schedule]
  P --> R[Course evidence retrieval]
  P --> D[Drafts and revisions]
  P --> F[Artifact and review services]
  UI --> C[Confirm displayed revision]
  C --> W[Publication service: ACL + version + idempotency]
  S --> DB[(PostgreSQL)]
  R --> DB
  D --> DB
  F --> DB
  W --> DB
  API --> T[Redacted traces]
  P --> T
  W --> T
```

Agent chooses allowlisted tools and parameters; backend validates types and authorizes from authenticated principal (never from model). State machine: resolve context -> clarify or call tools -> retrieve evidence -> synthesize structured response -> validate -> save draft or return result. Bound tool steps/retries/time budget. Tool errors are typed, not empty lists. No requirement claims without evidence; mark user-provided facts and proposed examples separately. Exact dates calculated using injected Clock and Asia/Yakutsk.

## Entities

Teacher, Course, Enrollment/ACL, Lesson, Document, DocumentVersion, EvidenceFragment, Assignment, Session, Draft, DraftRevision, PreviewConfirmation, Publication, Artifact, Submission, Review, TraceEvent. Draft revisions are immutable; version/content digest and source revisions pinned in preview. Confirmation binds authenticated teacher/session, course/group, draft/revision/hash and expiry. Confirm endpoint checks ACL again and locks revision; invalidated on edit/cancel; committed retry returns same publication ID, with DB unique key on draft+revision and idempotency key. For external LMS use outbox/reconciliation; MVP local publication ledger. Log only permitted IDs/statuses; eval artifacts separately with synthetic data.

## API contract (proposal)

- POST /sessions; POST /sessions/{id}/messages (SSE or JSON with answer, citations, cards, action requests, trace ID)
- GET /schedule; GET /courses/{id}/sources/{fragment}; GET /drafts; PATCH /drafts/{id} with expected version
- POST /drafts/{id}/preview; POST /confirmations/{id}/confirm; POST /confirmations/{id}/cancel
- GET /publications; GET /artifacts/{id}/download; POST /submissions
- Internal test-only endpoints for reset/faults/snapshots, disabled in production.

## Repo layout

```
apps/web/                 # teacher UI + evaluation dashboard
apps/api/lectra/
  agent/                  # graph, prompts, state, gateway
  tools/                  # registry, typed contracts
  domain/                 # permissions, versions, publication
  retrieval/              # BM25, optional embeddings, evidence
  artifacts/              # PPTX, SQL text, lesson documents
  reviews/                # static analysis, rubric, feedback
  observability/          # redacted traces
  api/                    # REST/SSE
fixtures/                 # synthetic docs, lessons, submissions
 evals/                   # suite, adapters, judges, metrics, reports
 tests/                   # unit, integration, UI e2e
```

## Milestones

0. Capability probe and rules confirmation. 1. Fixtures, DB and typed tools; official baseline; unit and integration tests. 2. Evidence retrieval and multi-turn context; draft workflow; publication transactions. 3. Editable artifacts and feedback, official UI E2E. 4. 60 scenario eval, independent judge calibration, ablations, holdout. 5. Source panel, one-click lesson pack, synthetic learning analytics, polished demo. Keep product features outside critical path until mandatory baseline passes.

## Evaluation experiment

A: prompt-only text baseline on read/generation tasks (unsupported actions honestly fail or N/A on a separately reported subset). B: tool-calling agent, lexical retrieval, shared non-bypassable security policy. C: B + structured state, grounding/validation and workflows. D: C + hybrid retrieval if allowed. Compare matched supported subsets, same model and budgets; safety never disabled in live app. Report failures, latency, token cost, p50/p95, pass@k and pass^k, claim grounding and coverage. Use locked holdout to prevent overfitting. No measured results yet.
