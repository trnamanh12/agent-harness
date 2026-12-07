# The Evolutionary Architecture Playbook
### How to Grow Complex Systems from First Principles Without Analysis Paralysis

> *"A complex system that works is invariably found to have evolved from a simple system that worked. A complex system designed from scratch never works and cannot be patched up to make it work. You have to start over with a working simple system."*  
> — **John Gall (Gall’s Law)**

---

## Executive Summary & Purpose

This guide is an end-to-end operational blueprint for **software engineers** and **autonomous AI agents**. It bridges the gap between high-level system requirements and ground-level execution, teaching you:
1. **The Psychology of Architecture:** How to eliminate the "Architect’s Illusion" and avoid mental shutdown when confronted with massive PRDs.
2. **The First-Principles Model of Computing:** Why all systems reduce to four elementary operations, and why modern tooling (caches, message queues, microservices, consensus engines) are merely earned band-aids.
3. **Failure-First Engineering:** How to design resilient systems by following a single packet through its lifecycle and asking four fatal questions.
4. **The 4-Step Evolutionary Algorithm:** An invariant-driven methodology to grow any software system incrementally from a 15-minute "walking skeleton" to a production-grade platform.
5. **Architectural Boundaries:** Decoupling business invariants from transport and storage plumbing.

> [!NOTE]
> This is a reference document explaining *why* systems must be built this way and *how* to think through evolution.
> For binding engineering rules, coding constraints, and operational quality gates, see [AGENTS.md](AGENTS.md).

---

# Part I: The Psychology of Systems Design

```
   ┌────────────────────────────────────────────────────────┐
   │                  THE ARCHITECT'S ILLUSION              │
   │  "I must design the entire 900-line PRD upfront:      │
   │   Consensus, LSM-Trees, CRC32, gRPC, Sharding..."       │
   └───────────────────────────┬────────────────────────────┘
                               │ Triggers
                               ▼
   ┌────────────────────────────────────────────────────────┐
   │             COGNITIVE OVERLOAD (7±2 SLOTS)             │
   │  Working memory exhausts. Fear of making mistakes.     │
   └───────────────────────────┬────────────────────────────┘
                               │ Leads to
                               ▼
   ┌────────────────────────────────────────────────────────┐
   │                  ANALYSIS PARALYSIS                    │
   │  Endless reading, diagramming, and zero running code.   │
   └───────────────────────────┬────────────────────────────┘
                               │ THE CURE: Gall's Law
                               ▼
   ┌────────────────────────────────────────────────────────┐
   │               THE 15-MINUTE WALKING SKELETON           │
   │  A crude, running loop with zero dependencies.         │
   │  Defeats the blank page. Fog of war clears.           │
   └────────────────────────────────────────────────────────┘
```

## 1. The Three Traps of the Developing Architect

When confronted with complex projects—such as distributed databases, high-throughput financial engines, or compiler pipelines—engineers and AI agents frequently stall. This is not an intellectual deficiency; it is an evolutionary response to unbounded complexity.

### Trap A: The "Architect’s Illusion" (Needing a Master Plan First)
* **The Illusion:** You inspect a polished, battle-tested system (e.g., a multi-raft storage engine with log replication, LSM compaction, CRC32 block verification, and gRPC streaming) and subconsciously hallucinate that a senior architect sat down on Day 1 and drafted the entire architecture from top to bottom.
* **The Reality:** **Nobody does that.** World-class systems start as embarrassingly naive scripts or single-struct in-memory loops. They evolve through continuous pressure, unit tests, failure hardening, and disciplined refactoring.
* **The Rule:** Architecture is not an immutable blueprint etched in stone; it is an **empirical hypothesis**. Your first milestone is not elegance; it is **observable existence**.

### Trap B: Swallowing the Ocean (Cognitive Bandwidth Overload)
* Human and agent working memory can hold only **4 to 7 distinct concepts** simultaneously (Miller's Law / Cowan's limit).
* If you attempt to juggle consensus heartbeats, disk fsync bottlenecks, serialization protocols, election timeouts, and network failure modes in your active memory all at once, your mind triggers a hard shutdown: **avoidance and analysis paralysis**.
* **The Antidote:** Partition the domain. Discard 90% of the requirements on Day 1. Work only on what can fit into a single mental function.

### Trap C: Conflating "Learning" with "Consuming Information"
* Binge-reading whitepapers, PRDs, and documentation creates a dopamine surge that mimics progress. However, it generates an accumulation of **untested, speculative knowledge**.
* Architectural mastery is not gained by staring at the map. It is gained by **clearing the fog of war one tile at a time with code that executes, fails, and passes**.

---

# Part II: First Principles of Computing Systems

Strip away framework hype, vendor marketing, and technical buzzwords. At the silicon, memory, and network layer, **every single software system on Earth does only four things**:

```
 ┌──────────────┐      ┌─────────────────────────┐      ┌──────────────┐
 │ 1. INGEST    │ ───► │ 2. ENFORCE & TRANSFORM  │ ───► │ 3. PERSIST   │
 │ Raw Input    │      │ Invariants & Domain Ops │      │ State Storage│
 └──────────────┘      └─────────────────────────┘      └──────────────┘
                               │
                               ▼
                       ┌──────────────┐
                       │ 4. EGRESS    │
                       │ Response/Out │
                       └──────────────┘
```

1. **Ingest (Data In):** Accepts raw bytes or payloads from an untrusted external entity (HTTP request, gRPC frame, sensor packet, CLI arg).
2. **Enforce & Transform (Business Invariants):** Validates payload structure, enforces inviolable domain rules, and computes state transitions.
3. **Persist (State):** Records state changes to a durable medium (append-only log, database, memory cell, disk block) so state survives termination.
4. **Egress (Data Out):** Dispatches a deterministic signal back to the environment (JSON response, protobuf binary frame, terminal output).

## The Band-Aid Fallacy: Earn Your Complexity

Every other layer you encounter—caches, message brokers, worker pools, microservices, consensus clusters—is not primary architecture. They are **band-aids** introduced to solve two engineering bottlenecks:
1. **Running out of speed** (Latency / Throughput saturation).
2. **Things crashing** (Fault domains / Hardware instability).

| Tool / Pattern | The Core Problem It Band-Aids | When to Adopt It ("Earn It") |
| :--- | :--- | :--- |
| **In-Memory Cache (Redis/Memcached)** | Database disk queries are too slow. | When DB queries measurably exceed latency budgets under measured load. |
| **Message Queue (Kafka/RabbitMQ)** | Main thread blocks waiting for I/O. | When synchronous request-response times out or chokes throughput. |
| **Microservices** | Team coordination overhead & blast radius. | When 50+ engineers collide on a single deploy pipeline. |
| **Distributed Consensus (Raft/Paxos)** | Single node cannot survive hardware death. | When uptime SLA requires surviving unannounced physical server failures. |
| **Spatial / Range Index (B-Tree/LSM/H3)** | Linear $O(N)$ scan of datasets is too slow. | When scan latency exceeds the operational budget ($>10\text{ms}$). |

> [!IMPORTANT]
> **The Golden Law of Complexity:** Never add an architectural dependency to solve a problem you have not yet measured in running code. Keep the system aggressively dumb until reality demands sophistication.

---

# Part III: The 4-Question Data Lifecycle (Failure-First Engineering)

To architect any feature or system, do not sketch 15 distributed services upfront. Take **one single packet of data** (a payment event, a key-value write, a location ping) and trace its complete journey from entry to rest. Interrogate it with the **Four Fatal Questions**:

```
                       [ Incoming Data Packet ]
                                  │
                                  ▼
         ┌──────────────────────────────────────────────────┐
         │ Q1: WHAT IF THE PACKET IS POISON?                │
         │ - Null bytes, negative values, corrupted buffer  │
         │ -> Action: Parse at border, don't validate deep  │
         └────────────────────────┬─────────────────────────┘
                                  │
                                  ▼
         ┌──────────────────────────────────────────────────┐
         │ Q2: WHAT IF THE SERVER DIES HALFWAY?             │
         │ - DB wrote, but notification didn't emit         │
         │ -> Action: Atomic transitions, WAL, Crash-only   │
         └────────────────────────┬─────────────────────────┘
                                  │
                                  ▼
         ┌──────────────────────────────────────────────────┐
         │ Q3: WHAT IF THIS PACKET ARRIVES TWICE?           │
         │ - Network retry storm, double-click submission   │
         │ -> Action: Idempotency keys, state machine locks │
         └────────────────────────┬─────────────────────────┘
                                  │
                                  ▼
         ┌──────────────────────────────────────────────────┐
         │ Q4: HOW WILL I KNOW WHEN IT BREAKS IN SILENCE?   │
         │ - Silent data drift, corrupted memory, bit rot   │
         │ -> Action: Invariant assertions, structured logs │
         └──────────────────────────────────────────────────┘
```

### 1. What if incoming data is poison?
* **Problem:** Callers send malformed data: empty keys, corrupted bytes, out-of-range scalars, or mutated shared buffers.
* **Defense:** **Parse at the boundary, isolate memory.** Strip structural uncertainty at the transport boundary. Never pass raw, untrusted pointers directly into your domain core without defensive copying or strict schema unmarshaling.

### 2. What if the machine dies halfway through?
* **Problem:** Power cuts midway through a write. State in volatile RAM is lost, or on-disk data is partially written and torn.
* **Defense:** Design for **Crash-Only Software**. Operations must be atomic. Write state changes to an append-only Write-Ahead Log (WAL) with `fsync` before mutating memory. On reboot, state must recover cleanly purely by replaying the log.

### 3. Can this run twice by accident?
* **Problem:** A network timeout causes the client to retry. Did you charge the credit card twice or duplicate an append?
* **Defense:** **Idempotency.** Every mutation must carry an identifier or be modeled as a deterministic state machine transition ($S \xrightarrow{\text{event}} S'$) where applying the same transition twice yields identical state without duplicate side-effects.

### 4. How will I know when it breaks in silence?
* **Problem:** No exception is thrown, but state has drifted, checksums are corrupted, or keys are silently missing.
* **Defense:** **Runtime Invariants & Integrity Verification.** Assert critical business invariants before and after state transitions. Attach CRC32 or cryptographic checksums to stored records so bit-rot is caught explicitly instead of returning silent corruption.

---

# Part IV: The 4-Step Mental Algorithm

When standing before any new project, feature, or assignment, apply this deterministic algorithm:

```
  [ Big Scary Problem / Massive Specification ]
                     │
                     ▼
  ┌──────────────────────────────────────┐
  │ Step 1: Ruthlessly De-scope          │ ──► Cut scope until embarrassingly simple
  └──────────────────┬───────────────────┘
                     ▼
  ┌──────────────────────────────────────┐
  │ Step 2: Build a Walking Skeleton     │ ──► Thin wire end-to-end (Minimal runnable loop)
  └──────────────────┬───────────────────┘
                     ▼
  ┌──────────────────────────────────────┐
  │ Step 3: Kent Beck's Trinity          │
  │   1. Make it WORK (Naive code)       │ ──► First test green
  │   2. Make it RIGHT (Clean boundaries)│ ──► Enforce invariants, decouple layers
  │   3. Make it FAST (Only if profiled) │ ──► Indices, concurrency, caches
  └──────────────────┬───────────────────┘
                     ▼
  ┌──────────────────────────────────────┐
  │ Step 4: Anchor in Invariants         │ ──► Preserve domain rules, ignore plumbing
  └──────────────────────────────────────┘
```

### Step 1: Ruthlessly De-scope Until It Feels "Too Simple"
If you don't know where to begin, **the task is too large**.
* Cut it in half. Cut it in half again.
* Cut until you feel slightly embarrassed by how trivial it looks.
* *Wrong starting point:* "I will build a multi-node distributed database with Raft, gRPC, LSM-Trees, and Prometheus dashboards."
* *Right starting point:* "Can I write a single in-memory hashmap with `Get` and `Put` protected by a mutex that passes a unit test?"

### Step 2: Build the "Walking Skeleton" (The Tracer Bullet)
A Walking Skeleton is a minimal implementation that connects the ultimate inputs to the ultimate outputs with zero flesh on its bones:
1. No complex persistence (use an in-memory map or array).
2. No heavy framework (use a plain function or loop).
3. No external distributed APIs (hardcode dummy endpoints).
4. No fancy UI (use standard output or test assertions).

> **Why this works:** Once the skeleton lives, you have crossed the chasm from *speculation* to *iteration*. You are no longer creating from scratch; you are refactoring an existing, working program.

### Step 3: Follow Kent Beck's Trinity
Never attempt all three at once:
1. **Make it Work:** Write the simplest, ugliest code that satisfies the test. Hardcode values, write straightforward inline blocks, skip abstractions.
2. **Make it Right:** Refactor. Extract domain classes, decouple transport from business rules, establish strict type signatures, and add invariants.
3. **Make it Fast:** Profile with real workloads. Only introduce caches, indexes, or asynchronous workers where measurements prove an actual bottleneck.

### Step 4: Anchor in Invariants, Not Technologies
Technologies (HTTP frameworks, database engines, RPC protocols) are ephemeral plumbing. They change across years and projects.
To maintain absolute mental clarity, anchor your design strictly in:
1. **What is the Current State?**
2. **What Event Occurred?**
3. **What Invariant Must Never Break?**

---

# Part V: Architectural Boundaries (Clean Layering)

To build software that does not rot into spaghetti, maintain strict boundaries based on business capability:

```
  [ External World / Client / Network ]
                    │
                    ▼
  ┌──────────────────────────────────────┐
  │ 1. TRANSPORT / HANDLER LAYER         │
  │    - REST, gRPC, CLI, WebSockets     │
  │    - Request deserialization         │
  │    - Status code / Error translation │
  └──────────────────┬───────────────────┘
                     │ (Calls)
                     ▼
  ┌──────────────────────────────────────┐
  │ 2. APPLICATION / SERVICE LAYER       │
  │    - Workflow orchestration          │
  │    - Coordinates domain & persistence│
  │    - Transaction boundaries          │
  └──────────┬───────────────────┬───────┘
             │ (Invokes)         │ (Uses)
             ▼                   ▼
  ┌───────────────────┐ ┌────────────────┐
  │ 3. DOMAIN CORE    │ │ 4. PERSISTENCE │
  │    - Pure Logic   │ │    & ADAPTERS  │
  │    - State Machine│ │    - DB repos  │
  │    - Invariants   │ │    - File / WAL│
  │    (Zero 3P Deps) │ │    - 3rd party │
  └───────────────────┘ └────────────────┘
```

* **Domain Core is Pure:** Never import transport frameworks (HTTP, gRPC) or persistence drivers directly into the Domain. The Domain contains only pure business logic, state machines, and mathematical invariants.
* **One-Way Dependency Flow:** `Transport → Service → Domain`. Infrastructure implements contracts/interfaces required by the application.
* *(For enforceable binding rules, directory layout blueprints, and file placement rules, see [AGENTS.md](AGENTS.md).)*

---

# Part VI: The Canonical Evolutionary Walkthrough

To see this playbook in action, observe how *any* mission-critical system evolves through 5 distinct pressure stages from an embarrassingly naive baseline to high-reliability production.

```
Stage 1: 15-Min Skeleton ──► Stage 2: Failure Defense ──► Stage 3: Boundary Decoupling
                                                                   │
                                                                   ▼
Stage 5: Distribution & Scale ◄── Stage 4: Earning Persistence ◄───┘
```

### Stage 1: The Walking Skeleton (Conquering the Blank Page)
* **Goal:** A working in-memory program that verifies core behavior.
* **Mechanism:** An in-memory data store (`map[string][]byte`) behind an interface (`Engine` with `Get`, `Put`, `Delete`).
* **Achievement:** Observable existence with green tests. Zero disk I/O, zero network, zero consensus.

### Stage 2: Failure Defense (Hardening Against the 4 Fatal Questions)
* **Goal:** Make state transitions atomic and resilient to external hazards.
* **Actions:**
  * *Poison Defense:* Clone byte slices on input/output so callers cannot mutate internal state behind your back.
  * *Crash Defense:* Append every mutation to an append-only log with CRC32 checksums before touching memory.
  * *Silent Error Defense:* Export explicit typed sentinel errors (`ErrKeyNotFound`, `ErrClosed`) instead of returning nil pointers or empty strings.

### Stage 3: Boundary Decoupling (Isolating the Core)
* **Goal:** Prevent external protocols from infecting domain logic.
* **Actions:** Decouple the Core Engine from network and serialization details. The Core operates solely on pure typed domain models. Transport adapters (CLI, gRPC, REST) translate external requests into internal commands.

### Stage 4: Earning Persistence & Scale (Driven by Profiling)
* **Goal:** Overcome physical hardware limits (RAM saturation, disk seek bottlenecks).
* **Actions:** Replace naive flat storage with hierarchical structures (e.g., MemTable + immutable SSTables + Bloom Filters) only when dataset size exceeds available memory.

### Stage 5: Earning Distribution (Surviving Hardware Death)
* **Goal:** Tolerate catastrophic physical node failure without losing linearizability.
* **Actions:** Introduce consensus (Raft/Paxos) and network transports only when high availability SLAs require surviving unannounced server crashes.

> [!TIP]
> **Repository Ground Truth:** In this repository, this exact 5-stage evolutionary journey is documented in concrete, runnable Go code—from `MemoryEngine` to `WAL`, `LSM`, and multi-node `Raft`. See [education.md](education.md) for the exhaustive step-by-step technical implementation.

---

## The Engineer's Oath

> 1. **I will not seek a perfect master plan;** I will create a simple working system and evolve it.
> 2. **I will not hold the entire system in my head;** I will isolate boundaries and rely on invariants.
> 3. **I will connect the start to the end on Day 1 with a thin wire.**
> 4. **I will make it work, then make it right, and only make it fast when profiled.**
> 5. **I will earn my complexity.**