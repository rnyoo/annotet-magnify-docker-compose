# Phase 10 — Data Sources as First-Class (Milvus + Neo4j)

_Author: design pass, 2026-04-26. Scope: turn data sources from an implicit gap into a first-class concept in Lens — declared during analysis, configured per-lens, and consumed at runtime by stack-specific generated tools (Milvus + Neo4j). Demoable-MVP scoped, not exploratory._

---

## 1. Goal

Today the streamlining initiative is complete (Phases 0–9), but every lens-generated tool is a stub function. There's no way for an agent to actually retrieve a contract PDF chunk from a vector store, traverse a document-entity graph, or compose hybrid retrieval. This phase makes data sources a first-class concept end-to-end:

- **Analysis pass** declares what data sources this lens needs (LLM-proposed from clarifications, user-confirmed).
- **Settings page** lets the user fill in concrete per-lens connection details (Milvus collection, Neo4j database).
- **Tool codegen** emits real Milvus + Neo4j tool implementations bound to those settings — not stubs.
- **Agents** that need retrieval get these tools wired in automatically.

Stack is fixed: **Milvus** (vector store) + **Neo4j** (graph store). Generic chunk schema across both, joined by `sha256`.

This phase does NOT include: ingestion (the user's separate Redis-PubSub pipeline owns that), or the integration contract for dropping the zip into the main app (deferred to a later phase once the main app is in scope).

---

## 2. What we have to work with

### 2.1 The user's existing infrastructure

- **Ingestion is theirs**: files → Redis PubSub → microservices → Milvus + Neo4j. Lens does NOT own ingestion.
- **Stack**: Milvus + Neo4j, fixed.
- **Schema** (per-user statement): generic chunk shape with `id`, `text`, `embedding`, plus metadata containing `source_file_name` and `sha256` (file hash). The `sha256` is the cross-store join key — same hash on a Milvus chunk and a Neo4j `Document` node.
- **Per-lens scope**: each lens gets its own Milvus collection and Neo4j database.

### 2.2 What's missing in Lens today

- No `analysis_results.data_sources` column. No analysis pass produces them.
- `Tool.generated_code` is per-tool stubs filled in by an LLM with no awareness of Milvus or Neo4j SDKs.
- No per-lens settings UI for connection details (Milvus URI, Neo4j URI, collection/database names).
- Agent specs reference tools by name but don't declare "needs retrieval over data source X."

---

## 3. Non-obvious decisions

Eight decisions; each has a recommendation.

### 3.1 Where do data sources come from?

| Option | How |
|---|---|
| **A. New analysis pass (12th)** | LLM proposes data sources from clarifications + domain context. User confirms in Settings. |
| **B. Manual declaration only** | Settings page is empty until user adds sources. No LLM involvement. |
| **C. Extend clarifications** | Add a dedicated clarification round on data sources. Drives the new pass. |

**Recommendation: A.** The LLM is strong at "contract management → needs document store + entity graph." User can edit/add manually after. Matches the existing 11-pass pattern (Entities, Intents, Ontology...).

### 3.2 Data source shape (analysis output)

Recommended shape on `analysis_results.data_sources`:

```json
{
  "sources": [
    {
      "name": "ContractDocuments",
      "type": "VectorStore",
      "description": "Contract PDFs and DOCs ingested into Milvus for semantic search"
    },
    {
      "name": "ContractGraph",
      "type": "GraphStore",
      "description": "Document → Section → Entity hierarchy in Neo4j"

    }
  ]
}
```

- **`type`**: enum — `VectorStore | GraphStore | FileSource | RestApi | EnterpriseSystem`. MVP scope: only `VectorStore` and `GraphStore` get codegen; the others are declarative-only (visible in Settings, no generated tools yet).
- **`name`**: PascalCase, used as the logical identifier across analysis + settings + codegen.

### 3.3 Connection details — where stored?

Per the answer: per-user URIs (one Milvus + one Neo4j cluster, shared across lenses), per-lens collection/database.

| Option | How |
|---|---|
| **A. New per-user `MilvusConfig` + `Neo4jConfig` rows + per-lens `data_source_config` column** | Two new models for cluster URIs + auth (mirror `ApiKey` pattern), plus `analysis_results.data_source_config` JSONB for per-lens overrides (collection name, database name). |
| **B. Just env vars** | `MAGNIFY_MILVUS_URI`, `MAGNIFY_NEO4J_URI` server-side; per-lens collection in JSONB. |
| **C. All in JSONB on the lens** | One `Lens.data_source_config` field with everything inline. |

**Recommendation: A.** Symmetric with the existing `ApiKey` model (encrypted, per-user). Per-user encryption matters since these are credentials. Per-lens overrides stay in JSONB for flexibility.

Need: alembic migration for two new tables (`milvus_configs`, `neo4j_configs`) and one new JSONB column (`analysis_results.data_source_config`).

### 3.4 Embedding + reranking strategy

The user's pipeline runs **MixedBread** for embeddings (paired with their chunking strategy) and **Jina Reranker** for post-retrieval reranking. The lens-generated tools call BOTH as HTTP endpoints — the lens never bundles the models.

Why HTTP-only (no fallback to a hosted API like Voyage):
- The query embedder MUST match the ingestion-side embedder. Different models produce incompatible vector spaces. Letting the generated tool fall back to a different model would silently break retrieval.
- Forcing explicit configuration prevents that drift; an unconfigured tool errors clearly instead of silently returning bad results.

Settings exposes two URLs (per-user, encrypted):

- **`embed_url`** — minimal contract:
  - Request: `POST {"text": "<query>"}`
  - Response: `{"embedding": [<float>, ...]}`
  - Generated code is ~10 lines with a clear comment block at the top: "Adjust the request/response shape if your team's MixedBread endpoint differs." Easy to swap.

- **`rerank_url`** — matches Jina's published rerank API (Jina Embeddings v2/v3 reranker):
  - Request: `POST {"query": "<query>", "documents": ["<text1>", "<text2>", ...], "top_n": <int>, "return_documents": false}`
  - Response: `{"results": [{"index": <int>, "relevance_score": <float>}, ...]}`
  - The generated code references the Jina API contract by name in its docstring.

**Default flow** in `vector_search`: embed query → Milvus top-K (K = k × 6, default k=5 → search 30) → Jina rerank → return top-k. Reranking is on by default; `vector_search(query, k=5, rerank=False)` skips it.

Fallbacks:
- `rerank_url` unset → skip rerank, return Milvus results directly with a one-time runtime warning.
- `embed_url` unset → raise a clear error. No silent fallback (would corrupt vector-space parity).

### 3.5 Generated tools — which ones?

For MVP-demoable scope, generate four tools when both Vector + Graph sources are declared:

1. **`vector_search`** — `search(query: str, k: int = 5, filter: dict | None = None, rerank: bool = True) -> list[Chunk]`. Embeds query (MixedBread via `embed_url`) → Milvus top-K (K=k×6 default to give the reranker headroom, e.g. k=5 → search 30) → Jina rerank via `rerank_url` → return top-k. `rerank=False` skips the rerank step.
2. **`graph_query`** — `query(cypher: str, params: dict | None = None) -> list[dict]`. Direct Cypher against the lens's Neo4j database.
3. **`document_lookup`** — `by_sha256(sha256: str) -> dict`. Cross-store: pulls all chunks for the given document hash from Milvus AND the document's entity neighborhood from Neo4j. Single call returning a stitched view. No embedding/reranking needed.
4. **`hybrid_retrieve`** — `retrieve(query: str, k: int = 5, expand: bool = True) -> list[Chunk]`. Calls `vector_search` (with rerank on), then for each top hit's `sha256` fetches the document's entity context from Neo4j → returns enriched chunks. The "intelligent" tool the LLM should reach for first.

When only one of Vector/Graph is declared, emit only the relevant tools (not the hybrid).

### 3.6 Generic chunk schema (the thing tools return)

```python
@dataclass
class Chunk:
    id: str
    text: str
    sha256: str
    source_file_name: str
    score: float = 0.0       # similarity score from vector search; 0.0 for graph-only
    metadata: dict[str, Any] = field(default_factory=dict)  # additional fields if present
    related_entities: list[dict] = field(default_factory=list)  # populated by hybrid_retrieve
```

Lives in `domain/chunks.py` (new file in zip). Tools import and return this type. Type stability matters since multiple agents may consume.

### 3.7 Settings UI placement

Per the answer: settings page based on declared sources. Where in Magnify?

| Option | Location |
|---|---|
| **A. New top-level "Data Sources" tab** | Sidebar entry in Lens studio (alongside Tools, Skills, Agents, etc.). |
| **B. Section inside Setup modal** | Same modal as API key, expanded with data source rows. |
| **C. Per-source detail in Tool studio** | When a tool is bound to a data source, show config inline. |

**Recommendation: A.** First-class concept deserves its own tab. UI:

- **Per-user infrastructure** (top section, encrypted on save):
  - Milvus URI + auth (username/password)
  - Neo4j URI + auth (username/password)
  - **Embed URL** (MixedBread endpoint) — required when any VectorStore source is declared
  - **Rerank URL** (Jina endpoint) — optional; if unset, `vector_search` skips the rerank step and warns once
- **Per-source cards** (one per declared data source): collection/database name + status indicator (green=ready, amber=partial config, red=no infra URIs).

### 3.8 How do agents bind to data-source tools?

Today: `Tool` rows are extracted from the analysis (Phase 1). They're decoupled from agents until skill links are inferred (Phase 1.5).

For Phase 10:
- Data-source-derived tools (`vector_search`, `graph_query`, `document_lookup`, `hybrid_retrieve`) are auto-created at `/build-system` time alongside analysis-extracted tools.
- They're tagged with `source: "data_source"` to distinguish from `analysis_extracted` and `manual`.
- An agent's skill_links infer them when the agent's role mentions retrieval/search/lookup. Phase 1.5 fallback already handles this generically by tool-name overlap.

No new analysis pass needed for binding — the existing 1.5 inference covers it.

---

## 4. Output structure (post-Phase-10 zip)

```
domain/
  chunks.py                  # NEW — generic Chunk dataclass
  ...                        # existing entities/relationships/training/ontology/labels
data_sources/                # NEW package
  __init__.py
  milvus_client.py           # connection helper (reads env / config)
  neo4j_client.py            # connection helper
tools/
  vector_search_tool.py      # NEW (auto-emitted, not stub)
  graph_query_tool.py        # NEW (auto-emitted, not stub)
  document_lookup_tool.py    # NEW (auto-emitted, not stub)
  hybrid_retrieve_tool.py    # NEW (auto-emitted, not stub)
  ...                        # existing analysis-extracted tools
.env.example                 # extended with MILVUS_URI, NEO4J_URI, EMBED_URL, RERANK_URL
requirements.txt             # adds pymilvus, neo4j (httpx already present)
README.md                    # extended with data-source section
```

---

## 5. Files touched

**Backend**:

| File | Change |
|---|---|
| `backend/models.py` | Add `MilvusConfig`, `Neo4jConfig` per-user models. Add `data_source_config` JSONB column to `AnalysisResult`. |
| `backend/alembic/versions/...` | Two new migrations (one for the new tables, one for the new column). |
| `backend/schemas.py` | Add response/create/update schemas for the new models + `data_sources` field on `AnalysisResultResponse`. |
| `backend/routers/data_sources.py` | **NEW.** CRUD for `MilvusConfig`, `Neo4jConfig`. POST upserts per-user (mirrors api_keys pattern). |
| `backend/routers/build_system.py` | New `_extract_data_source_tools()` helper auto-creates `vector_search`, `graph_query`, `document_lookup`, `hybrid_retrieve` Tool rows when matching data sources are declared. Mark `source="data_source"`. |
| `backend/services/data_source_codegen.py` | **NEW.** Templates for `data_sources/milvus_client.py`, `data_sources/neo4j_client.py`, the four tool files, and `domain/chunks.py`. Reads connection details from env vars / lens config. |
| `backend/routers/export.py` | Wire data-source codegen. Override `Tool.generated_code` for data-source tools (don't rely on the per-tool LLM codegen path). Update `_env_example()` and `_readme()`. |

**Frontend** (`frontend/magnify.html`):

| Surface | Change |
|---|---|
| Pass runners | New `runDataSourcesPass({apiKey, u, ctx, seed, entityNames, intentsCatalog})`. Composer calls it after Entities + Intents. |
| Sidebar | New "🗄️ Data Sources" tab (top-level under Lens). |
| Data Sources studio | Per-user config fields for Milvus URI / Neo4j URI / embed URL (saved via new endpoint, encrypted). Below: card per declared source with collection/database name, status. |
| Setup modal | Optional second section: "Data infrastructure (Milvus + Neo4j)" — quick-set the three URIs without going to the new tab. |

---

## 6. Sub-phases

- **10A — Data model + analysis pass + Settings page** (~1 day). Models + migration + schemas + new analysis pass (LLM-proposed sources) + new "Data Sources" sidebar tab + per-user config form. **Pause**: confirm a fresh lens emits a sensible `data_sources` list and the Settings page accepts URIs.
- **10B — Tool codegen** (~1 day). `data_source_codegen.py` emits Milvus client, Neo4j client, four tool files, `domain/chunks.py`. Wire into `/export`. **Pause**: download zip, inspect generated tool code; spot-check that imports are correct.
- **10C — Auto-create data-source Tool rows + agent binding** (~0.5 day). `_extract_data_source_tools()` runs at `/build-system`. Phase 1.5 inference picks them up for retrieval-flavored agents. **Pause**: confirm an agent like "ContractAnalyzer" gets `hybrid_retrieve` linked.
- **10D — Smoke against a running Milvus + Neo4j** (~0.5 day). Spin up a docker-compose with both, drop a test chunk, verify the generated `vector_search` returns it. Validates that the codegen actually produces working code, not just compiling code.

**Total: ~3 days** for MVP-demoable.

---

## 7. Locked defaults (per the "use sensible defaults" call)

The contract specifics will come from the data team later. For Phase 10 we lock these defaults so the workflow is end-to-end functional from day one. Each is easy to swap when real specs land — every generated file calls these out in a top-of-file comment.

- **Source-type coverage**: only `VectorStore` + `GraphStore` get codegen. `FileSource` / `RestApi` / `EnterpriseSystem` are declarable but stub-only.
- **Embed contract**: `POST {"text": str}` → `{"embedding": [floats]}`. Single-string input. (Batch can be added when the actual contract is known.)
- **Rerank contract**: matches Jina's documented API — `POST {"query", "documents":[str], "top_n", "return_documents": false}` → `{"results":[{"index", "relevance_score"}]}`.
- **Auth**: username/password for both Milvus and Neo4j, encrypted server-side via the existing `encrypt_value` service (mirrors `ApiKey`). Token/IAM is a future polish.
- **Generated tool error semantics**: empty `list[Chunk]` on no-results (let the agent decide next step). Network/auth failures raise.
- **Chunk schema**: generic `Chunk` dataclass with `metadata: dict` for source-specific fields. Lens-specific extensions deferred.
- **Chunking**: assumed to be ingestion-side (the user's pipeline). Lens never chunks at runtime. If MixedBread chunking turns out to be a server-side endpoint the lens needs to call, we add a third URL post-MVP.

Each generated file (`vector_search_tool.py`, `hybrid_retrieve_tool.py`, etc.) opens with a docstring naming the assumed contract and pointing at where to adjust if the real one differs. Three-line edits to swap, no architecture change.

---

## 8. Recommended next step

Wait for sign-off on §3 decisions and §7 questions. Then ship in order: 10A (model + analysis + UI) → 10B (codegen) → 10C (binding) → 10D (real Milvus/Neo4j smoke). Defer Phase 11 (chat harness) until 10 is solid.
