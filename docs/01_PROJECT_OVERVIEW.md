# RepoMind – Project Overview

> Document: 01_PROJECT_OVERVIEW.md  
> Phase: 5 Complete (RAG Engine & FastAPI Benchmark Verified)  
> Date: 2026-12-07

---

## What is RepoMind?

RepoMind is an **AI-powered GitHub Repository Intelligence Platform**. It allows developers to connect any GitHub repository and then ask natural-language questions about its code.

Instead of reading thousands of lines of source code to understand a codebase, you ask RepoMind:

- *"How does the authentication flow work?"*
- *"Where are database queries made?"*
- *"Are there any hardcoded secrets?"*
- *"Compare this repo's architecture with my other project."*

RepoMind analyzes the **actual source code** (not just the README), builds a semantic search index, and uses a local AI model to answer questions with citations pointing to real file paths and line numbers.

---

## Why Does This Exist?

Every developer faces the same problem: joining a new project or exploring an unfamiliar codebase takes days or weeks. The code is scattered across hundreds of files. The documentation is outdated. No one knows the full picture.

RepoMind solves this with three technologies working together:

1. **Code Intelligence** — Parses source files to extract functions, classes, imports, and relationships
2. **RAG (Retrieval-Augmented Generation)** — Finds the most relevant code for your question before asking the AI
3. **Local LLM** — Generates answers using the retrieved code as context, with source citations

---

## Key Features (At Completion)

| Feature | Description |
|---------|-------------|
| GitHub Integration | Connect public and authorized private repositories |
| Code Intelligence | Parses 7 languages: Python, JS, TS, Java, Go, C, C++ |
| AI Chat | Natural-language Q&A with file/line citations |
| Architecture Visualization | Interactive dependency graphs |
| AI Agents | 5 specialized agents (analysis, docs, bugs, security, architecture) |
| Documentation Generator | Auto-generate README and API docs |
| Security Scanner | Detect hardcoded secrets and unsafe patterns |
| Repository Comparison | Compare two codebases side-by-side |
| 100% Local & Free | Runs on your machine. No paid APIs. |

---

## How It Works (High Level)

```
1. User connects a GitHub repository URL
2. RepoMind fetches the file tree via GitHub API
3. Each source file is parsed: functions, classes, imports are extracted
4. Code units are converted to semantic vectors (embeddings)
5. Vectors are stored in ChromaDB (a local vector database)
6. User asks a question
7. The question is also converted to a vector
8. ChromaDB finds the most similar code chunks (semantic search)
9. Those chunks + the question are sent to the local LLM (Ollama)
10. The LLM generates an answer using the retrieved code as context
11. The answer includes citations: file path + line numbers
```

---

## Technology Stack Summary

| Component | Technology | Why |
|-----------|-----------|-----|
| Backend API | FastAPI (Python 3.11) | Async, fast, auto-docs |
| Database | PostgreSQL 16 (Docker) | Reliable, structured data |
| Vector Store | ChromaDB | Local, embedded, free |
| LLM | Ollama + qwen2.5:3b | Local, free, CPU-capable |
| Embeddings | BAAI/bge-small-en-v1.5 | Local, 120 MB, high quality |
| AI Framework | LangChain + LangGraph | RAG and agent orchestration |
| Frontend | React + TypeScript + Vite | Modern, type-safe UI |
| Styling | Tailwind CSS | Utility-first, consistent |

---

## Development Status

See [PROJECT_STATUS.md](../PROJECT_STATUS.md) for live status.

**Current Phase:** Phase 5 — RAG Engine Complete (Phases 0–5 verified cleanly; 10-question FastAPI benchmark passed). For trusted local development only until Phase 9 authentication is implemented.
