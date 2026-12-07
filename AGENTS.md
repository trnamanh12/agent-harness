# AGENTS.md — Universal Repository Engineering Rules

> **Note for Agents & Engineers:** This document defines the binding operational rules, coding constraints, and quality gates for modifying this codebase. For the theoretical rationale, psychological mental models, and evolutionary methodology, refer to [guide.md](guide.md).

Only use caveman mode when implementing, writing, or editing code.
Do NOT use caveman mode when planning, explaining, or answering questions.

---

## Mission

Produce small, correct, maintainable changes that fit the existing system. Optimize for **verified behavior and clear boundaries**, not lines of code, commits, or agent throughput.

Treat the repository as the primary source of project context: its structure, interfaces, tests, and documented decisions. Use this file for durable working rules, not as a substitute for reading the code. Do not introduce separate agent-memory or retrieval systems unless the task genuinely requires them.

---

## 1. Understand before editing

1. **Read applicable documentation:** Read the root and local `AGENTS.md` files, [FAILURE_MODES.md](FAILURE_MODES.md), project README, build configuration, and relevant contracts.
2. **Locate by business capability:** Trace the concept across domain models, services, transport handlers, storage adapters, and existing tests before introducing new patterns.
3. **Trace callers & contracts:** Identify the smallest set of files that should change. Never edit code without first tracing its callers and data flow.
4. **Follow conventions only when sound:** An existing shortcut in nearby code is not permission to replicate technical debt. Favor documented architecture and verified invariants.
5. **Postmortem-first for complex patterns:** Before introducing a non-trivial architectural pattern, tool, or distributed dependency, check [FAILURE_MODES.md](FAILURE_MODES.md) and understand its documented production failure modes and trade-offs.
6. **No speculative complexity:** Before adding complexity for a hypothetical, near-impossible concurrency or security edge case, explain it clearly to the user first: the exact failure it prevents, its likelihood, and the code cost. Only proceed with user approval.


---

## 2. Architectural boundaries & Directory layout

Organize by **business capability**, maintaining strict separation of concerns across layers:

```
[ External World / Transport ] ──► [ Application Service ] ──► [ Domain Core ]
                                              │                      ▲
                                              ▼                      │
                                   [ Persistence / Adapters ] ───────┘ (implements contract)
```

| Layer | Primary Duty | Absolute Prohibition |
| :--- | :--- | :--- |
| **Domain Core** | Business concepts, state representation, mutations, invariants | Never import transport protocols, I/O drivers, database packages, or UI frameworks. Must remain pure logic. |
| **Application / Service** | Use case workflows, transaction boundaries, coordinating domain and storage | Never parse raw wire payloads directly or bypass persistence abstractions. |
| **Transport / Handler** | Request deserialization, status codes, protocol adaptation (gRPC, HTTP, CLI) | Never make core domain decisions or execute raw database queries. |
| **Persistence / Adapter** | Infrastructure implementation of domain storage contracts (disk, DB, network) | Never dictate business policy or alter invariants. |

### Directory & File Organization Blueprint (Where to place code)

To ensure clear ownership and avoid speculative nesting, follow this standard evolutionary layout:

```text
├── cmd/                           # Application entry points (main packages, CLI runners, server bootstrapping)
│   └── <app-name>/main.go         # Wires up dependencies; strictly no core business logic
├── proto/ or api/                 # External contracts, wire schemas, RPC definitions (Protobuf, OpenAPI)
├── <capability>/                  # Domain capability package (e.g., storage, consensus, billing, auth)
│   ├── <concept>.go               # Domain types, state mutations, and invariant assertions
│   ├── <concept>_test.go          # Colocated unit tests asserting domain behavior
│   ├── service.go                 # Orchestrates use cases and coordinates domain with storage (if needed)
│   └── <adapter>.go               # Protocol adaptation or storage driver implementation (if localized)
└── internal/                      # (For large multi-package projects) Private packages not exposed to external callers
```

### File Placement Rules for Agents
1. **Organize by capability, not technical role:** Group code by the business capability it serves (`storage/`, `consensus/`, `auth/`), NEVER create horizontal junk drawers like `controllers/`, `models/`, `utils/`, or `helpers/`.
2. **Colocate tests with implementation:** Place unit tests in the exact same directory alongside the source file they verify (`foo_test.go` directly next to `foo.go`). Never hide unit tests in an isolated, distant folder tree.
3. **Flat first, nest only when earned:** 
   - When a capability has under 5–7 files, keep them together in a flat package.
   - Only split into subdirectories (`domain/`, `adapter/`) when a distinct sub-boundary develops substantial independent complexity or a stable interface.
4. **Name files after domain concepts, not design patterns:** Use descriptive, capability-driven file names (`wal.go`, `sstable.go`, `compaction.go`). Avoid vague names (`common.go`, `base.go`, `manager.go`, `handler_utils.go`).
5. **Existing conventions override:** When modifying an established project, respect its current file layout conventions (e.g. flat package structure in small/medium projects). Do not perform unsolicited directory restructurings or introduce new top-level directories without explicit requirement.

### Boundary Rules
- **One-way dependency flow:** Transport ──► Application Service ──► Domain Core. Infrastructure adapters implement interfaces declared by the domain or application. Avoid dependency cycles. These layer boundaries, contract purity (`<= 30` lines, stdlib-only protocols), file placement, and naming rules are mechanically enforced by [test_architecture.py](tests/architecture/test_architecture.py) and [contracts_test.py](src/harness/contracts/contracts_test.py).
- **Parse at the border, validate once:** Cleanse and deserialize untrusted external inputs once at the transport boundary into strongly-typed values. Do not pass untyped maps, raw JSON, or ambiguous dictionaries deep into the domain.
- **Invariant protection:** Domain invariants must be enforceable independent of transport handlers.
- **Fewest boundaries with clear ownership:** Merge or avoid layers that only forward calls without adding meaningful abstraction.

---

## 3. Code quality: anti-scaffolding & YAGNI

- **Never generate multi-file scaffolding upfront:** Do not create empty directory trees (`models/`, `controllers/`, `services/`, `schemas/`) before an end-to-end runnable loop or focused unit test exists. Evolve the structure as code passes tests.
- **Prefer simple code over speculative abstraction:** Match clear, well-tested patterns. Avoid premature generalization, meta-programming, and unearned third-party dependencies.
- **Inline single-use logic:** Do not prematurely extract logic used only once into helper functions unless it isolates genuine complexity.
- **No silent failures:** Never introduce broad catch/ignore blocks (e.g., bare `except:`, `except Exception: pass`, unlogged branches, or suppressed linter directives). Bare or silently swallowed broad exception handlers are rejected by [test_architecture.py](tests/architecture/test_architecture.py).
- **Refactor locally:** Fix immediate technical debt within the change scope. If broader debt blocks safe work, flag it as a separate task; do not silently expand scope.
- **Never hard-code secrets:** Respect tenant isolation, authentication, and data privacy boundaries.

---

## 4. Use types and contracts as quality gates

- **Prefer explicit types:** Avoid `any`, raw untyped maps, unchecked casts, and equivalent escape hatches unless strictly justified.
- **Keep definitions synchronized:** Synchronize wire contracts (Protobuf, OpenAPI, TypeScript definitions) with backend implementations.
- **Never hand-edit generated code:** Always update the source schema and regenerate via standard tools.
- **Compilation is necessary, not sufficient:** A passing type check cannot prove runtime invariants, crash recovery, or concurrency safety.

---

## 5. Feedback loop: cheapest check first

Verify changes in order of increasing cost:

```
1. Format / Compile / Lint  ──►  2. Focused Unit Tests  ──►  3. Integration Tests  ──►  4. CI & Race Audits
```

1. **Format / compile / type-check / lint:** Catch syntax and structural errors immediately (`ruff format --check`, `ruff check`).
2. **Focused unit & architectural tests:** Validate domain invariants, edge cases, state transitions, and architectural boundary checks (`tests/architecture/test_architecture.py`).
3. **Integration tests:** Verify real paths across transport, storage, and persistence adapters (`tests/adversarial/`, `tests/e2e/`).
4. **CI & race checks:** Run race detectors, chaos simulations, and full test suites before finalizing.

### Tool & Action Reversibility Gate (Safe-to-Undo vs. Permanent)
Split every tool and agent action by blast radius before execution or registration (cataloged in [FAILURE_MODES.md](FAILURE_MODES.md)):
- **Safe / Read-Only (`search_tools`, `read_file`, `git_ops(status|diff)`):** Zero mutation; allowed by default except protected secret paths (`is_secret_path`).
- **Reversible Workspace Mutations (`edit_file`, `rewrite_function`):** Undoable via git; require interactive approval (`ask`), exact `expected_text` or `ast.parse` pre-validation, atomic write (`tempfile` + `os.fsync` + `os.replace`), and post-edit Ruff verification.
- **Permanent / High-Blast-Radius (`git_ops(commit)`, `run_shell`):** Hard-gated by `DANGEROUS_COMMAND_PATTERNS`, secret-reference denial, fail-closed interactive `ask` (`default_deny_callback`), strict `--non-interactive` segment allowlist (`_matches_allowlist`), and `ProcessGroupRunner` timeout isolation. Never expose unguarded permanent actions without a mechanical policy and reversibility entry in [FAILURE_MODES.md](FAILURE_MODES.md).

### The 4 Resilience Gates (Checklist before PR / Commit)
Every meaningful feature or mutation must pass these gates:
- [ ] **Poison Input:** Invalid, empty, or malformed data is rejected at the boundary without runtime panic or internal state corruption.
- [ ] **Crash Halfway:** If the process is terminated mid-operation, persistent state remains clean or fully recoverable on restart (atomic updates, WAL replay).
- [ ] **Arrives Twice:** Re-applying the exact same payload/event produces the same deterministic result without duplicate side-effects (idempotency).
- [ ] **Silent Breakage:** Invariants assert correct states; missing data or closed components return explicit sentinel errors, not silent nil/empty fallbacks.

---

## 6. Work in bounded tasks

Every task must establish:
- **Ownership:** Specific files or modules being modified.
- **Goal:** Observable system behavior, not vague "refactoring".
- **Acceptance criteria:** Explicit expected behavior including boundary failure cases.
- **Definition of done:** Verified code, passing tests, and updated contracts.

Prefer small, reviewable diffs. Avoid drive-by formatting, broad renames, or unrelated dependency updates.

---

## 7. Experiment safely

When engineering uncertainty arises:
1. Formulate an explicit hypothesis and measurable pass/fail signal.
2. Test in an isolated sandbox, benchmark, or focused test file.
3. Observe actual failure modes rather than speculating.
4. Add regression tests for discovered edge cases before declaring the solution complete.

---

## 8. Turn mistakes into hard rules (Failure Taxonomies & Mechanical Gates)

Never patch repeat agent mistakes or production regressions with vague prompt wording or prose reminders alone. Every mistake must become a durable lesson backed by an automated check:

1. **Catalog every failure mode:** Record each recurring mistake, edge-case failure, or safety gap (`FM-XX`) in [FAILURE_MODES.md](FAILURE_MODES.md) with its symptom, root cause, reversibility tier, and enforcement location.
2. **Split tools by reversibility:** Classify every tool and action as **Safe / Read-Only**, **Reversible Workspace Mutation**, or **Permanent / High-Blast-Radius** in [FAILURE_MODES.md](FAILURE_MODES.md), and enforce matching guards in [policy.py](src/harness/hooks/policy.py) and tool schemas.
3. **Encode a mechanical gate, not a wish:** Fix the source of failure in code—add a Pydantic validator, `SecurityPolicy` deny rule, atomic I/O wrapper, AST check in [test_architecture.py](tests/architecture/test_architecture.py), or focused regression test—so the exact mistake fails CI automatically.
4. **Generalize sparingly to `AGENTS.md`:** Keep this root file sharp, enforceable, and concise; add a directive here only when a lesson generalizes across the repository.
