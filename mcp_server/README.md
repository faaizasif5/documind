# DocuMind MCP server

Lets an MCP client such as Claude Code or MCP Inspector list, search and read your DocuMind
documents. It runs on your computer, talks to the client over stdio, and calls the DocuMind REST
API with your personal API key. It can't upload, delete or chat.

| Tool | What it does |
|---|---|
| `list_documents` | Your documents with their IDs, page counts and status |
| `search_documents` | Passages by meaning, optionally from one document |
| `read_page` | The text of one page |

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `DOCUMIND_API_KEY` | required | Personal API key (user menu → API keys) |
| `DOCUMIND_API_URL` | `http://127.0.0.1:8000/api/v1` | API base URL. Must be `https` unless it is your own computer |

## Development

```powershell
python -m venv .venv ; .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
ruff check . ; ruff format --check . ; mypy . ; pytest -q
```
