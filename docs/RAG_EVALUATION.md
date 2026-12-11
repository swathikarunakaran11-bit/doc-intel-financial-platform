# DocIntel GenAI 2.0 — RAG Evaluation (`RAG_EVALUATION.md`)

## 1. Retrieval Configuration

- **Embedding Model**: `sentence-transformers/all-MiniLM-L6-v2` (CPU execution, 384 dimensions)
- **Chunking**: `DocumentChunker` (`chunk_size=700`, `chunk_overlap=120`, page-aware + structured-fields summary chunk)
- **Scoring**: Hybrid retrieval (`0.72 * dense_cosine + 0.28 * lexical_overlap`) in `SQLiteHybridVectorStore`
- **Relevance Threshold**: `RAG_MIN_SCORE = 0.25`
- **Context Budget**: `RAG_MAX_CONTEXT_CHARS = 6000`
- **Corpus Indexed**: `81` chunks across `17` persisted financial documents in `doc_intelligence.db`

## 2. Empirical Retrieval Benchmark (Observed Output)

| Query | Warm Latency | Top-1 Retrieved Source | Top-1 Hybrid Score | Dense | Lexical | Observation |
| :--- | :---: | :--- | :---: | :---: | :---: | :--- |
| `What are total assets in Consolidated Balance Sheet 2025?` | 19,202 ms (cold load) | `Consolidated Balance Sheet 2025.pdf` (p.1) | `0.7728` | `0.6974` | `0.9667` | Exact target document & page retrieved at Rank 1 |
| `What is the revenue or total income in Profit and Loss 2018?` | 72 ms | `Consolidated Profit & Loss 2018.pdf` (p.1) | `0.6614` | `0.5427` | `0.9667` | Exact target document & page retrieved at Rank 1 |
| `What is the operating cash flow in Cash Flow Statement 2018?` | 74 ms | `Consolidated Cash Flow Statement 2019.pdf` (p.1) | `0.6923` | `0.5857` | `0.9667` | Rank 1 is 2019 CF (includes comparative 2018 column); Rank 2 is 2018 CF (`0.6626`) |
| `What is the total amount on invoice X00016469619?` | 79 ms | `batch2-0499.jpg` (p.1) | `0.6523` | `0.7018` | `0.5250` | Rank 2 is `X00016469619.jpg` (`0.6445`, `lex=0.80`) |
| `Quantum particle physics fusion reactor` | 78 ms | *(0 hits returned)* | `< 0.15` | — | — | Out-of-domain query rejected cleanly by relevance threshold |

## 3. Key Findings

1. **Cold vs. Warm Latency**: First-time CPU loading of PyTorch + `all-MiniLM-L6-v2` takes ~19 seconds; subsequent warm retrieval across 81 chunks completes in **72–79 ms**.
2. **Comparative Statements Overlap**: Multi-year statements (e.g., 2019 Cash Flow containing 2018 comparative figures) match queries for the prior year with high relevance, so `top_k >= 3` ensures both primary and comparative documents enter context.
3. **Out-of-Domain Rejection**: Setting `RAG_MIN_SCORE = 0.25` (with stopword filtering in lexical overlap) filtered out all chunks on out-of-domain queries, preventing irrelevant context injection.
4. **LLM Answer Grounding**: End-to-end grounded Q&A was verified with mocked LLM responses in automated tests (`test_api_endpoints_end_to_end`) and with live HTTP `POST /api/v1/qa/ask` without credentials returning `503 LLM_NOT_CONFIGURED` cleanly without fabricating answers.
