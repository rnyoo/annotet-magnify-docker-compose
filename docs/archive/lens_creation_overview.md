# Lens Creation — Lay of the Land

**Status**: foundational reference, 2026-05-07
**description**: explain end-to-end what Magnify does, why each step exists, and where the system has gaps. Anchor for future-improvements roadmap.

---

## What Magnify is, in one sentence

**Magnify takes a domain expert's intent and produces a runnable AI assistant for that domain — by progressively reducing ambiguity until there's enough signal to generate code.**

Every step exists to extract one specific kind of signal that the runtime needs. Nothing in the pipeline is decorative.

---

## The pipeline, end to end

### 1. Problem statement
A single paragraph: *"Help me analyze IT budget variance against actuals across programs and projects."*

This anchors **everything** downstream. Without it, the LLM has nothing to ground on — analysis would produce generic placeholders. The problem statement is the seed; clarifications + analysis amplify it. **Highest leverage input in the system.**

### 2. Clarifications (3 rounds)
Problem statements are always under-specified. The LLM generates clarifying multiple-choice questions to **force the SME to make explicit the choices the LLM would otherwise guess at**.

- **Round 1** — core entities ("which budget periods do you track?")
- **Round 2** — workflows / integrations ("real-time alerts or daily reports?")
- **Round 3** — schema granularity ("track at program-level or project-level?")

Each round narrows the design space. The SME sees what choices are being made and can correct. The confidence score reflects how much signal has been captured (capped at 95%).

### 3. The 12-pass analysis

Given the problem + clarifications, twelve LLM passes extract structured artifacts. Each pass solves a specific runtime problem:

| Pass | Extracts | Why the runtime needs it |
|---|---|---|
| **Entities** | Domain nouns (Contract, Vendor, Budget) | Tools need typed inputs/outputs; agents reason about objects |
| **Intents** | User verbs (AnalyzeVariance, CreateContract) | Intent router sends queries to the right agent |
| **Ontology** | Class hierarchy + axioms | Agents reason about relationships, not just instances |
| **Training Data** | Labeled examples ("show me Q3 spend" → AnalyzeVariance) | Few-shot prompts injected into agent system prompts |
| **Skills** | Reusable capability compositions | Avoid duplicating tool-calling logic across agents |
| **Agents** | Specialist roles (BudgetAnalyzer, ContractManager) | Divide-and-conquer; each agent owns part of the domain |
| **Agent DAG** | Execution order + dependencies | DAG mode runs agents level-by-level when needed |
| **Classification** | Topic categories (Budget Question vs Vendor Inquiry) | Orthogonal signal to intent for the dispatcher |
| **Annotation Labels** | NER labels (VENDOR_NAME, AMOUNT, DATE) | GLiNER tool extracts structured fields from user queries |
| **Org Alignment** | Change-management plan | Documentation for the human side (not runtime) |
| **Data Sources** | Declared infra (Milvus, GraphDB, REST API, etc.) | Tools know where to fetch from |
| **Quality Scorecard** | 10-dimension AI grading | Tells the SME if the lens is good before exporting |

### 4. Build System (⚡ Generate Agentic System)

Turns the analysis into actual Python:

- Extracts Tool / Skill / Agent rows from the analysis (deduplicates, junctions wired)
- Spec generation — LLM produces a JSON spec per Tool/Skill/Agent (input schema, output schema, business logic, error handling)
- Code generation — LLM produces a Python module per artifact, following the v2 runtime contract (`async def execute(**kwargs) -> dict`, `TOOL_METADATA` with hints, etc.)
- Auto intent_routing inference — single LLM call that maps each intent to the agent(s) that handle it
- Quality gates — compile + AST sanity check; auto-fix on SyntaxError; flag unknown imports

### 5. Export (📦 Download Project)

Packages everything into a runnable zip:

```
agents/_base.py          # static Agent base class with Anthropic/OpenAI tool-use loop
agents/<name>_agent.py   # generated subclasses — NAME, SYSTEM_PROMPT, TOOL/SKILL/AGENT_NAMES
tools/<name>_tool.py     # async execute(**kwargs); _mock_response + TOOL_MOCK_MODE switch
skills/<name>_skill.py   # bounded sub-agent loops
routing/intent_router.py # single-dispatch classifier
routing/classifier.py    # topic classifier
domain/                  # entities, ontology, annotation labels (Pydantic types)
data_sources/            # generated clients for declared sources
tool_registry.py / skill_registry.py / agent_registry.py
orchestrator.py          # DAG runtime for --full mode
main.py                  # entrypoint, builds ChatClient adapter from env
server.py                # FastAPI /chat endpoint
README.md / AUDIT.md / ROLLOUT.md / requirements.txt / .env.example
```

### 6. Beam (the runtime)

Hosts the zip, exposes `/chat` to end users. Calls the agent loop on every turn; the agent's LLM decides which tools/skills to call.

---

## Why so many artifacts?

An "AI assistant" actually needs all of them:

- **Vocabulary** — entities, ontology, annotation labels (what concepts exist)
- **Dispatcher** — intents, classification classes (where to route a request)
- **Workers** — agents, skills, tools (who does the work)
- **Grounding** — training data, ontology axioms (how to anchor responses)
- **Plan** — agent DAG, data sources (order of operations + where data lives)

Each pass solves one of these problems. They're complementary, not redundant.

---

## Gaps, ranked by impact

These are honest gaps that emerged from a system-level review. Some are 1-day fixes; others are weeks. None are blockers — Magnify works today — but each one is a meaningful product improvement.

### 1. Problem statement gets the least scrutiny despite being the highest-leverage input
**Symptom**: SME types one paragraph and we proceed. If the problem is too vague ("help with finance"), every downstream artifact is generic.
**Fix**: LLM-grade the problem statement first ("you said X but didn't say who the users are, what data exists, what success looks like — fill these gaps") before letting the SME hit Generate Analysis. Show the assessment + suggested rewrite.

### 2. Outcomes-first preview is missing
**Symptom**: SME commits to a 12-pass analysis (~3 min, ~$0.30) before seeing what the assistant will actually do.
**Fix**: Generate 3-5 sample conversations from the problem statement *alone* — *before* analysis. SME validates "the system gets it" cheaply, then commits. Cuts most iterate-and-regret loops.

### 3. Intents vs Classification overlap
**Symptom**: Intents = "what does the user want to do" (CreateProject). Classes = "what is this message about" (Project Setup). In practice ~80% overlap on most lenses.
**Fix**: Either merge into a single classifier, or make Classes optional with a clear "you only need this if your messages need topic-routing separate from intent-routing" hint.

### 4. Tool schema vs real data schema gap
**Symptom**: Tools are scaffolding by design — the LLM imagines an input/output shape from the spec, but the user's real APIs have different shapes. Mock data or `NotImplementedError` until manually wired. The 🔌 Connect Tool affordance helps but only one tool at a time.
**Fix**: Ask the user to upload an OpenAPI spec / DB schema / sample payloads upfront, ground the entire tool layer on real shapes. Move "real data first" up to be a pre-analysis step.

### 5. Realignment buttons buried in three places
**Symptom**: When an SME adds an intent, training data + few-shots + classifier don't auto-resync. We have 🔄 Re-tag Training, 🎯 Map Intents, 🧬 Map Classes in Agent Studio but they're three manual buttons in three different places.
**Fix**: Single **Sync Domain** button that runs all three. Or auto-trigger on detected drift (e.g. when intents are edited and the user navigates to Agent Studio).

### 6. Skills are propose-then-inline
**Symptom**: The Skills analysis pass generates 5-10 skills regardless of reuse; build_system inlines the single-use ones into agents (we shipped this already).
**Fix**: Stop generating single-use skills in the first place — tighten the Skills analysis prompt to propose only genuinely shared abstractions (used by 2+ agents).

### 7. Some 12-pass outputs aren't wired to runtime
**Symptom**: Org Alignment, ROLLOUT.md, AUDIT.md are generated but ignored at runtime — they're documentation for humans. Worth keeping (helps the SME communicate the project) but the UI presents them alongside runtime artifacts.
**Fix**: Group docs vs. runtime artifacts in the sidebar/tabs. Label clearly so SMEs know which are required for the AI vs which are change-management collateral.

### 8. No "test before deploy" loop inside Magnify
**Symptom**: SME can preview routing in chat-preview but can't actually run the agents until they download the zip + spin up Beam. Long feedback loop.
**Fix**: With the new ChatClient layer (Magnify multi-LLM, 2026-05-06), we can run the agent loop *inside Magnify* against mock-mode tools. Full conversation preview in the Studio, no Beam roundtrip needed for SMEs to validate.

### 9. Confidence score doesn't reflect runtime reality
**Symptom**: Build-time confidence (current) is based on clarification depth + free-text length. "92% confidence" before any tool is connected is misleading.
**Fix**: Add a second score post-Generate System reflecting "% of tools wired, % of intents tested, % of agents smoke-pass." Build-time confidence becomes "design quality"; runtime confidence becomes "deployment readiness."

### 10. No scope check on problem statement
**Symptom**: A 1-line problem produces a 100-line lens; a 100-line problem produces a 1000-line lens. Some lenses end up with 70 tools because the problem statement was too broad.
**Fix**: Before analysis, the LLM estimates lens size from the problem statement and warns if too broad. "Your problem implies 4-7 agents and 15-20 tools — is that the scope, or should we narrow?"

---

## How these gaps relate

- **Gaps 1, 2, 10** are all about **better entry-state validation** — getting the SME to a high-quality problem statement before burning tokens on analysis.
- **Gaps 3, 6, 7** are about **simplifying the artifact set** — fewer concepts, less duplication, clearer intent.
- **Gaps 4, 8, 9** are about **closing the build-to-runtime loop** — making it cheap to validate that the lens actually works before shipping.
- **Gap 5** is about **eliminating implicit dependencies** the SME has to hold in their head.

Together these are the FDE's job today: triage a vague problem statement, pick the right scope, run the pipeline, validate against real data, sync downstream after edits, smoke-test before deploying. Closing each gap shifts one more responsibility from the FDE to the SME.

---

## Roadmap context

This document was created on 2026-05-07 from a system-level review. The user has agreed to fix the top 3 first (gaps 2, 4, 5) and then attempt all 10. See subsequent commits + memory entries for the implementation as it lands.
