# Phase 8 — Quality Scorecard Feedback Loop (design)

_Author: design pass, 2026-04-25. Scope: close the feedback loop on the Quality Scorecard pass — surface low-scoring dimensions in the Results UI as actionable per-pass regenerate buttons, and emit the scorecard as `AUDIT.md` in the exported zip. Audit severity LOW (row 11 of §3 in `streamlining_audit.md`)._

---

## 1. Goal

The Quality Scorecard pass produces 10 scored dimensions summing to 100 (`analysis_results.quality_scorecard`). Today it's rendered as a read-only "report card" in the Results UI — strengths, gaps, recommendations — but the user has no way to act on those recommendations short of re-running the entire 11-pass analysis. This phase closes the loop:

- **Surface low-scoring dimensions** with a **🔄 Regenerate this pass** button per dimension.
- **Re-run the scorecard** automatically after a regen, so the user sees their score improve in real time.
- **Emit `AUDIT.md`** in the export zip so the scorecard ships alongside the runnable code.

Unlike Phases 4–7, this phase has **no zip codegen** beyond `AUDIT.md`. It's primarily a **frontend refactor + UX improvement** with one small backend addition.

---

## 2. What we have to work with

### 2.1 Scorecard payload shape (real data)

```json
{
  "overallScore": 82,
  "summary": "...",
  "strengthsSummary": "...",
  "gapsSummary": "...",
  "dimensions": [
    {
      "icon": "🎯",
      "name": "Intent Coverage",
      "score": 10,
      "maxScore": 12,
      "rationale": "Good intent coverage with 15 intents spanning...",
      "recommendations": [
        "Add intents for integration and automation workflows",
        "Include intents for compliance and audit operations",
        "Expand collaboration and stakeholder management intents"
      ]
    }
  ]
}
```

Stored at `analysis_results.quality_scorecard`. Each dimension has exactly 6 fields. Fixed shape; stable.

### 2.2 The 10 dimensions and their analysis-pass mapping

From `frontend/magnify.html:2845`, the canonical list with max scores:

| Dimension | Icon | Max | Maps to analysis pass |
|---|---|---|---|
| Entity Richness | 🧩 | 12 | Entities |
| Relationship Completeness | 🔗 | 8 | Entities (relationships subfield) |
| Intent Coverage | 🎯 | 12 | Intents |
| Classification Quality | 🏷️ | 10 | Classification |
| Label Taxonomy | 🔖 | 8 | Annotation Labels |
| Ontology Depth | 🧬 | 10 | Ontology |
| Training Data Quality | 📝 | 12 | Training Data |
| Agent Architecture | 🤖 | 10 | Agent Orchestration |
| Org Alignment Quality | 🏛️ | 8 | Org Alignment |
| Context Specificity | 🔍 | 10 | Cross-pass (no single source) |

Mapping is **implicit by name** — no explicit table in code today. We'll create one in this phase.

### 2.3 What we do NOT have

- **No standalone pass regeneration.** `genAnalysis()` (`frontend/magnify.html:2718`) is monolithic — runs all 11 passes sequentially. There's no way to re-run, say, just the Intents pass.
- **No regeneration buttons in `ResSC`** (`frontend/magnify.html:1225–1254`). It's currently read-only.
- **No `AUDIT.md` in the export zip.** `backend/routers/export.py` doesn't reference `quality_scorecard`.
- **No mapping table dimension → pass.** Will need one.

---

## 3. Non-obvious decisions

Six decisions; each has a recommendation.

### 3.1 Where does pass regeneration run — frontend or backend?

| Option | How |
|---|---|
| **A. Frontend** | Refactor `genAnalysis()` into 11 named per-pass functions. 🔄 button calls the matching one client-side. Mutates state and PATCHes the column. |
| **B. Backend endpoints** | New `POST /lenses/{id}/passes/{name}/regenerate`. Move the LLM call to the backend, update DB. |
| **C. Hybrid** | Frontend orchestrates; backend executes. |

**Recommendation: A (frontend).** Magnify already runs all analysis passes client-side. Moving one pass to the backend creates an inconsistent split (server-runs-Intents but client-runs-Entities). The proper "all passes server-side" migration is a separate, much bigger initiative — out of scope. Keep the architecture coherent.

**Side benefit:** zero new backend endpoints. Phase 8 is mostly a frontend refactor.

### 3.2 What's a "low" score?

| Option | Rule |
|---|---|
| **A. Below 80% of maxScore** | Score 9/12 = 75% → low. Score 10/12 = 83% → not low. |
| **B. Below `maxScore - 2`** | Hardcoded 2-point gap. Catches almost everything. |
| **C. Always show button** | Every dimension gets a 🔄 button. |
| **D. Below configurable threshold** | Module constant `LOW_SCORE_THRESHOLD = 0.80`, user-tweakable. |

**Recommendation: D, with default 0.80.** Threshold-tiered styling reuses the Phase 4 pattern (HIGH/MID/LOW). Cap the button to genuinely low scores so the UI doesn't clutter. Module constant lets users override. Suggested tiers:

- ≥ 90%: green badge, no button
- 70–89%: yellow badge, 🔄 button visible
- < 70%: red badge, 🔄 button + amber "needs attention" highlight

### 3.3 What does "regenerate this pass" actually do?

Two-step problem: re-run the pass, then re-score.

| Option | Behavior |
|---|---|
| **A. Pass-only** | Re-run just the pass. Don't re-score. User must manually click "Re-score" if they want updated numbers. |
| **B. Pass + auto-rescore** | Re-run the pass, then auto-re-run the Quality Scorecard pass too. 2x LLM calls per click. |
| **C. Configurable** | UI checkbox: "Re-score after regen" (default on). |

**Recommendation: B (auto-rescore).** Closes the feedback loop properly. One extra LLM call per regen is an acceptable cost for "I clicked, my score went up". Add a small delay between calls to give the user a chance to see the new pass output before the rescore overwrites the loading state.

### 3.4 What about Context Specificity (cross-pass dimension)?

Maps to no single pass — it scores domain documentation and clarification quality across all passes. Can't be regenerated by re-running a single LLM call.

| Option | Behavior |
|---|---|
| **A. No 🔄 button** | Show recommendations only; user must edit clarifications manually then re-run full analysis. |
| **B. 🔄 button re-runs all 11 passes** | Same as a full `genAnalysis()` re-run, but scoped to "improve context specificity". |
| **C. 🔄 button re-runs scorecard only** | Re-score against existing data. Doesn't actually fix anything but shows whether the score moved. |

**Recommendation: A.** Don't promise something we can't deliver. Show recommendations + a static note like "Cross-pass dimension — improve via Setup → Domain Context, then run full Generate". Honest UX.

### 3.5 AUDIT.md format

| Option | Format |
|---|---|
| **A. Simple markdown** | Headers per dimension, score table, recommendations as bullet lists. |
| **B. Structured YAML/JSON** | Machine-readable; user parses themselves. |
| **C. Both** | `AUDIT.md` + `audit.json`. |

**Recommendation: A.** Mirrors Phase 9 (`README.md` / `ROLLOUT.md`) ergonomics. Markdown is what humans actually read; if a user wants structured data they already have `analysis_results.quality_scorecard`. Format:

```markdown
# Quality Scorecard

**Overall: 82/100 — B**

> Summary text here...

## Strengths
...

## Priority Gaps
...

## Dimensions

### 🎯 Intent Coverage — 10/12 (83%)

Good intent coverage with 15 intents spanning...

**Recommendations:**
- Add intents for integration and automation workflows
- Include intents for compliance and audit operations
```

### 3.6 Empty / partial scorecard

Same pattern as Phases 5/6/7: don't fail. Emit `AUDIT.md` with a "no scorecard available" note when the pass hasn't run.

---

## 4. Output structure

```
AUDIT.md   ← NEW (in zip root, alongside README.md)
```

Frontend changes are in-place — no new files.

---

## 5. Files touched

| File | Change |
|---|---|
| `frontend/magnify.html` | **Refactor `genAnalysis()`**: extract per-pass async helpers (`runEntitiesPass()`, `runIntentsPass()`, ..., `runScorecardPass()`) into a flat lookup `PASS_RUNNERS = {"Entity Richness": runEntitiesPass, ...}`. Update `ResSC` (`ScorecardBarRow`) to render a 🔄 button on dimensions below the threshold. Wire button to call the appropriate runner + re-run scorecard. |
| `backend/services/audit_codegen.py` | **NEW.** Pure-template: takes `analysis_results.quality_scorecard` and emits `AUDIT.md`. |
| `backend/routers/export.py` | Call `generate_audit_markdown(...)`, write `AUDIT.md` into zip. |

### 5.1 The `genAnalysis()` refactor (size estimate)

Current `genAnalysis()` is one ~150-line async function calling 11 passes back-to-back. After refactor:

- `runEntitiesPass(state)` — calls Entities prompt, updates `state.results.entities`.
- `runIntentsPass(state)` — calls Intents prompt with the existing entity list as context.
- `runOntologyPass(state)` — calls Ontology prompt.
- ... (one per pass)
- `runScorecardPass(state)` — calls Scorecard prompt with all upstream pass output.
- `runFullAnalysis(state)` — composes the above sequentially (preserves current behavior).

Estimated: ~2 hours of careful extraction. Each runner is ~10–20 lines. Tests: confirm `genAnalysis()` calls the new composed function and produces identical output.

### 5.2 Dimension → runner map

```javascript
const PASS_RUNNERS = {
  "Entity Richness":           runEntitiesPass,
  "Relationship Completeness": runEntitiesPass,   // shares the Entities pass
  "Intent Coverage":           runIntentsPass,
  "Classification Quality":    runClassificationPass,
  "Label Taxonomy":            runLabelsPass,
  "Ontology Depth":            runOntologyPass,
  "Training Data Quality":     runTrainingPass,
  "Agent Architecture":        runAgentsPass,
  "Org Alignment Quality":     runOrgAlignmentPass,
  "Context Specificity":       null,  // no-op; show recommendations only
};
```

Two dimensions sharing the Entities runner is intentional — a regen of Entities will update both Entity Richness AND Relationship Completeness scores when the scorecard re-runs.

---

## 6. Work plan (sub-phases)

- **8A — `genAnalysis()` refactor** (~0.5 d). Extract 11 per-pass runners. Compose them in `runFullAnalysis()`. Confirm full re-run produces identical output. **Pause**: full Generate Agentic System works exactly as before.
- **8B — Per-dimension regenerate UI** (~0.5 d). Add 🔄 button to `ScorecardBarRow` when below `LOW_SCORE_THRESHOLD`. Wire to `PASS_RUNNERS`. After pass succeeds, auto-trigger `runScorecardPass()`. Threshold-tiered styling. **Pause**: click 🔄 on a low-scoring dimension, watch pass re-run + score update.
- **8C — `AUDIT.md` codegen + export** (~0.25 d). `audit_codegen.py` (pure markdown template), wire into `export.py`. **Pause**: download zip, confirm `AUDIT.md` reads naturally.

**Total: ~1.25 days**, well below the audit's 2–3 day estimate. Frontend refactor is the bulk; codegen is trivial.

---

## 7. Open questions

1. **Refactor location**: confirm frontend-only (recommendation), or move some/all passes to backend as part of this phase?
2. **Low-score threshold**: 80% (recommendation), 70%, or other?
3. **Auto-rescore**: enabled by default after regen (recommendation), or behind a checkbox?
4. **Context Specificity dimension**: no 🔄 button (recommendation, honest UX) or always-on full re-run?
5. **AUDIT.md in zip**: confirm "always emit, even when scorecard is empty" pattern?
6. **History tracking**: should we cache previous scorecards (e.g., last 3) for trend visualization? Out of scope for Phase 8 by default — confirm.

---

## 8. Recommended next step

Wait for sign-off on §3 decisions and §7 questions. Then ship in order: 8A (refactor — no user-visible change) → 8B (per-dimension button — UX win) → 8C (AUDIT.md — small zip addition).
