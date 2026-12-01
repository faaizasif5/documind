# DocuMind

**Ask questions about your PDFs and get answers you can check.** Upload a document, ask in plain English,
and every answer points to the file and page it came from.

### [Try the live app](https://documind-eight-alpha.vercel.app/)

Sign in with Google. The first request can be slow while the free server wakes up.

## What it does

- **Answers with sources.** Replies stream in as they're written, with the page behind each point.
- **Real conversations.** Follow-ups like "why does that matter?" work, and big questions are split into
  smaller searches.
- **Research mode.** An AI agent searches, reads pages and shows its steps before it answers.
- **Works with Claude Code.** An [MCP server](mcp_server/README.md) lets AI tools search your documents,
  using a read-only key you can revoke.
- **Dependable uploads.** Processing continues after a restart, and you can follow its progress.
- **Private.** Your documents are visible only to your account, and the original PDF is deleted after
  processing.

## Measured, not guessed

I tested changes to search and prompts against a fixed set of questions, and kept what helped.

| | Before | After |
|---|---|---|
| Right pages found in the top 5 results | 84% | **93%** |
| Answer correctness (out of 5) | 4.2 | **4.7** |
| Stays faithful to the document (out of 5) | 4.7 | **4.9** |
| Attacks hidden in a PDF that worked (scored automatically) | 47% | **3%** |

Hybrid search and reranking were tested and left out, because they didn't help enough to justify
themselves. Tests use three public NIST documents, and an AI judge scores the answers. The last row uses
attacks kept aside until the defence was finished. Every result is in [the full
report](docs/V2_RESULTS.md).

## Built like a production app, for $0

- **Secure:** Google sign-in, per-user isolation enforced by the database, defences against malicious
  documents, and usage limits.
- **Reliable:** background processing that resumes, time limits on every answer, and clear errors.
- **Tested:** strict type checks and automated tests, and every pull request is checked for a drop in
  search quality.
- **Observable:** optional tracing of speed and cost that never records your questions or documents.
- **Free to run:** everything runs on free tiers, so it's designed around tight limits.

## How it works

```text
Upload  ->  read the pages  ->  make them searchable  ->  ready
Ask     ->  plan the search ->  find the best pages   ->  answer with sources
```

| | |
|---|---|
| **Frontend** | Next.js, TypeScript, Tailwind CSS |
| **Backend** | Python, FastAPI |
| **Data and sign-in** | PostgreSQL with pgvector, Supabase |
| **AI** | Gemini for search, Groq for answers |
| **Hosting** | Vercel, Render, Supabase |

## Run it yourself

You need Python 3.12+, Node.js 20+, a Supabase project, and free Gemini and Groq API keys.

1. **Backend:** follow [`backend/README.md`](backend/README.md)
2. **Frontend:** follow [`frontend/README.md`](frontend/README.md)

## Explore the code

- [Backend](backend/README.md): API, ingestion and database
- [Frontend](frontend/README.md): web app
- [Evaluations](backend/evals/README.md): how quality and attacks are measured
- [MCP server](mcp_server/README.md): connect Claude Code

**Current limits:** text-based PDFs only (no scans), up to 10 MB. Chats aren't saved after a refresh.
