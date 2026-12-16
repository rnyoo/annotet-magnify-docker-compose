"""Phase 10D smoke test — runs the data-source codegen output against real
Milvus (Lite, file-based) + Neo4j (docker compose -f docker-compose.smoke.yml).

What this validates:
  - The Python code emitted by data_source_codegen actually imports and runs.
  - Milvus client → real `pymilvus` connection → real collection search.
  - Neo4j client → real bolt driver → real Cypher execution.
  - vector_search / graph_query / document_lookup / hybrid_retrieve all return
    the expected shapes.

What this does NOT validate:
  - The user's specific embedder/reranker contracts (we mock the embed endpoint).
  - The user's exact Milvus schema (we use the documented chunk shape).

Usage:
  # 1. Bring up Neo4j
  docker compose -f docker-compose.yml -f docker-compose.smoke.yml up -d neo4j
  # 2. Install deps in your local env (or run the script in the magnify-app container):
  pip install pymilvus neo4j httpx
  # 3. Run the script
  docker compose exec -T app python /app/scripts/smoke_10d.py
"""
from __future__ import annotations

import asyncio
import importlib.util
import os
import socket
import sys
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

# ── Mock embed server ──────────────────────────────────────────────────────


_EMBED_DIM = 384  # picked to match a common small embedder; the smoke uses a
                  # constant vector so cosine ranking depends only on what we
                  # insert vs query, both of which use the same constant.
_FIXED_VECTOR = [0.1] * _EMBED_DIM


class _EmbedHandler(BaseHTTPRequestHandler):
    def log_message(self, *args, **kwargs):  # silence stderr spam
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        _ = self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        import json
        self.wfile.write(json.dumps({"embedding": _FIXED_VECTOR}).encode())


def _start_embed_server() -> tuple[HTTPServer, int]:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    server = HTTPServer(("127.0.0.1", port), _EmbedHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, port


# ── Milvus Lite seed ──────────────────────────────────────────────────────


def _seed_milvus(db_path: str, collection_name: str) -> None:
    from pymilvus import MilvusClient, DataType

    client = MilvusClient(uri=db_path)
    if client.has_collection(collection_name):
        client.drop_collection(collection_name)

    schema = client.create_schema(auto_id=False, enable_dynamic_field=True)
    schema.add_field(field_name="id", datatype=DataType.VARCHAR, max_length=64, is_primary=True)
    schema.add_field(field_name="text", datatype=DataType.VARCHAR, max_length=2000)
    schema.add_field(field_name="sha256", datatype=DataType.VARCHAR, max_length=128)
    schema.add_field(field_name="source_file_name", datatype=DataType.VARCHAR, max_length=512)
    schema.add_field(field_name="vector", datatype=DataType.FLOAT_VECTOR, dim=_EMBED_DIM)

    index_params = client.prepare_index_params()
    index_params.add_index(field_name="vector", metric_type="COSINE", index_type="FLAT")
    client.create_collection(
        collection_name=collection_name,
        schema=schema,
        index_params=index_params,
    )

    rows = [
        {"id": "c1", "text": "The first contract clause governs payment terms net 30.",
         "sha256": "abc123", "source_file_name": "contract_a.pdf", "vector": _FIXED_VECTOR},
        {"id": "c2", "text": "The second clause covers liability and indemnification.",
         "sha256": "abc123", "source_file_name": "contract_a.pdf", "vector": _FIXED_VECTOR},
        {"id": "c3", "text": "Termination terms apply 60 days after written notice.",
         "sha256": "def456", "source_file_name": "contract_b.pdf", "vector": _FIXED_VECTOR},
    ]
    client.insert(collection_name=collection_name, data=rows)
    print(f"  Milvus: inserted {len(rows)} chunks into {collection_name!r}")


# ── Neo4j seed ──────────────────────────────────────────────────────────────


def _seed_neo4j(uri: str, username: str, password: str, database: str) -> None:
    from neo4j import GraphDatabase

    driver = GraphDatabase.driver(uri, auth=(username, password))
    with driver.session(database=database) as session:
        session.run("MATCH (n) DETACH DELETE n")
        session.run("""
        CREATE (d:Document {sha256: 'abc123', source_file_name: 'contract_a.pdf'})
        CREATE (s1:Section {position: 1, name: 'Payment'})
        CREATE (s2:Section {position: 2, name: 'Liability'})
        CREATE (e1:Entity {name: 'NetTerms', type: 'concept'})
        CREATE (e2:Entity {name: 'Indemnification', type: 'concept'})
        CREATE (d)-[:HAS_SECTION]->(s1)
        CREATE (d)-[:HAS_SECTION]->(s2)
        CREATE (s1)-[:MENTIONS]->(e1)
        CREATE (s2)-[:MENTIONS]->(e2)
        """)
    driver.close()
    print("  Neo4j: seeded 1 document, 2 sections, 2 entities")


# ── Generate the data-source modules and load them as a fake `tools` package ──


def _build_tool_modules(work_dir: Path, milvus_db: str, milvus_collection: str, neo4j_database: str):
    """Use data_source_codegen to emit the modules into work_dir, then add
    work_dir to sys.path so we can import them as `tools.*` and `data_sources.*`.
    """
    from backend.services.data_sources.data_source_codegen import generate_data_source_modules

    data_sources_payload = {
        "sources": [
            {"name": "ContractDocs", "type": "VectorStore", "connection_hint": "Milvus Lite",
             "description": "Contract chunks(used for semantic search)"},
            {"name": "ContractGraph", "type": "GraphStore", "connection_hint": "Neo4j 5.x",
             "description": "Document/section/entity graph (used for traversal)"},
        ]
    }
    config_payload = {
        "ContractDocs": {"milvus_collection": milvus_collection},
        "ContractGraph": {"neo4j_database": neo4j_database},
    }
    warnings: list[str] = []
    files = generate_data_source_modules(data_sources_payload, config_payload, warnings)
    for path, src in files.items():
        target = work_dir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(src)
    sys.path.insert(0, str(work_dir))


# ── Test driver ─────────────────────────────────────────────────────────────


def _run_tool(label: str, fn, *args, **kwargs):
    print(f"\n=== {label} ===")
    try:
        result = asyncio.run(fn(*args, **kwargs))
        print(f"  PASS — result type={type(result).__name__}")
        return result
    except Exception as exc:
        print(f"  FAIL — {type(exc).__name__}: {exc}")
        traceback.print_exc()
        return None


def main():
    work = Path(tempfile.mkdtemp(prefix="magnify_smoke_"))
    print(f"work dir: {work}")

    milvus_db = str(work / "milvus.db")
    milvus_collection = "smoke_chunks"
    neo4j_uri = os.environ.get("NEO4J_SMOKE_URI", "bolt://localhost:7687")
    neo4j_user = os.environ.get("NEO4J_SMOKE_USER", "neo4j")
    neo4j_pw = os.environ.get("NEO4J_SMOKE_PW", "smoketest123")
    neo4j_db = "neo4j"  # default db; community edition only has one

    print("\nseeding Milvus Lite…")
    _seed_milvus(milvus_db, milvus_collection)
    print("seeding Neo4j…")
    _seed_neo4j(neo4j_uri, neo4j_user, neo4j_pw, neo4j_db)

    print("\nstarting embed server…")
    server, port = _start_embed_server()
    embed_url = f"http://127.0.0.1:{port}"
    print(f"  embed server listening on {embed_url}")

    # Set env that the generated clients read.
    os.environ["MAGNIFY_MILVUS_URI"] = milvus_db  # MilvusClient(uri=...) accepts a file path for Lite
    os.environ["MAGNIFY_MILVUS_USERNAME"] = ""
    os.environ["MAGNIFY_MILVUS_PASSWORD"] = ""
    os.environ["MAGNIFY_NEO4J_URI"] = neo4j_uri
    os.environ["MAGNIFY_NEO4J_USERNAME"] = neo4j_user
    os.environ["MAGNIFY_NEO4J_PASSWORD"] = neo4j_pw
    os.environ["MAGNIFY_EMBED_URL"] = embed_url
    os.environ["MAGNIFY_RERANK_URL"] = ""  # skip rerank — no rerank server in smoke

    print("\ngenerating + loading tool modules…")
    _build_tool_modules(work, milvus_db, milvus_collection, neo4j_db)

    # The vector_search tool calls `client.search(...)` with output_fields that
    # include 'metadata' — Milvus Lite returns dynamic fields differently. We
    # accept whatever shape comes back. The assertion is that it returns a
    # non-empty list of Chunks.

    from tools.vector_search_tool import execute as vector_search
    from tools.graph_query_tool import execute as graph_query
    from tools.document_lookup_tool import execute as document_lookup
    from tools.hybrid_retrieve_tool import execute as hybrid_retrieve

    results: dict[str, bool] = {}

    chunks = _run_tool(
        "vector_search('contract clause', source='ContractDocs', k=2)",
        vector_search, "contract clause", "ContractDocs", k=2, rerank=False,
    )
    results["vector_search"] = bool(chunks) and len(chunks) >= 1
    if chunks:
        for c in chunks[:2]:
            print(f"    chunk id={c.id!r}  sha256={c.sha256!r}  text={c.text[:60]!r}")

    rows = _run_tool(
        "graph_query('MATCH (d:Document)-[:HAS_SECTION]->(s) RETURN d.sha256, count(s) AS sections', source='ContractGraph')",
        graph_query, "MATCH (d:Document)-[:HAS_SECTION]->(s) RETURN d.sha256 AS sha256, count(s) AS sections",
        "ContractGraph",
    )
    results["graph_query"] = bool(rows) and rows[0].get("sections", 0) >= 1
    if rows:
        for r in rows:
            print(f"    row: {r}")

    look = _run_tool(
        "document_lookup(sha256='abc123')",
        document_lookup, "abc123", "ContractDocs", "ContractGraph",
    )
    results["document_lookup"] = bool(look) and len(look.get("chunks", [])) >= 1
    if look:
        print(f"    chunks={len(look.get('chunks', []))}  entities={len(look.get('entities', []))}")
        for e in look.get("entities", [])[:3]:
            print(f"      entity: {dict(e)}")

    enriched = _run_tool(
        "hybrid_retrieve('payment terms', expand=True)",
        hybrid_retrieve, "payment terms", "ContractDocs", "ContractGraph", k=2, expand=True,
    )
    results["hybrid_retrieve"] = bool(enriched) and len(enriched) >= 1
    if enriched:
        for c in enriched[:2]:
            print(f"    chunk sha256={c.sha256!r}  related_entities={[e.get('name') for e in c.related_entities]}")

    server.shutdown()
    print("\n" + "=" * 60)
    print("Phase 10D smoke results:")
    for tool, ok in results.items():
        print(f"  {'PASS' if ok else 'FAIL'}  {tool}")
    overall = all(results.values())
    print(f"\n  Overall: {'PASS' if overall else 'FAIL'}")
    sys.exit(0 if overall else 1)


if __name__ == "__main__":
    main()
