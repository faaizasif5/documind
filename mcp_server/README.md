# DocuMind MCP server

Lets an MCP client such as Claude Code or MCP Inspector list, search and read your DocuMind
documents. It runs on your computer, talks to the client over stdio, and calls the DocuMind REST
API with your personal API key. It can't upload, delete or chat.

| Tool | What it does |
|---|---|
| `list_documents` | Your documents with their IDs, page counts and status |
| `search_documents` | Passages by meaning, optionally from one document |
| `read_page` | The text of one page |

## Install

Needs Python 3.12 or newer. From the repository root:

```powershell
python -m venv mcp_server/.venv
mcp_server\.venv\Scripts\python.exe -m pip install ./mcp_server
```

## Use it in Claude Code

1. In DocuMind, open the user menu, choose **API keys** and create a key.
2. Put the key in an environment variable. This asks for it, so it stays out of your command
   history:

   ```powershell
   $env:DOCUMIND_API_KEY = Read-Host "DocuMind API key"
   ```

3. Save this as `documind-mcp.json`, with the full path to the Python you installed into. Claude
   Code fills in `${DOCUMIND_API_KEY}`, so the key itself is never in the file:

   ```json
   {
     "mcpServers": {
       "documind": {
         "command": "C:/path/to/documind/mcp_server/.venv/Scripts/python.exe",
         "args": ["-m", "documind_mcp"],
         "env": {
           "DOCUMIND_API_KEY": "${DOCUMIND_API_KEY}",
           "DOCUMIND_API_URL": "http://127.0.0.1:8000/api/v1"
         }
       }
     }
   }
   ```

4. Start Claude Code from the same terminal:

   ```powershell
   claude --mcp-config documind-mcp.json
   ```

For the live app, use `https://documind-rhrm.onrender.com/api/v1` as `DOCUMIND_API_URL`, and a key created
there.

On macOS or Linux the Python is at `mcp_server/.venv/bin/python`.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `DOCUMIND_API_KEY` | required | Personal API key (user menu → API keys) |
| `DOCUMIND_API_URL` | `http://127.0.0.1:8000/api/v1` | API base URL. Must be `https` unless it is your own computer |

## Safety

- The key can only list, search and read. Revoke it any time in the user menu.
- Text from your documents is marked as data, and the client is told not to follow instructions
  in it. A malicious PDF could still try to mislead an AI, so check before acting on an answer.
- Searches are limited to 20 a minute per user.

## Development

```powershell
python -m venv .venv ; .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
ruff check . ; ruff format --check . ; mypy . ; pytest -q
```
