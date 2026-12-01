# DocuMind frontend

Next.js 14 (App Router) client for the DocuMind API. Signed-out visitors see the marketing page at `/`;
signed-in users get the app at the same address.

## Stack

- Next.js 14, TypeScript, Tailwind CSS v3, shadcn/ui (Radix)
- Supabase SSR for Google sign-in
- TanStack Query for documents and API keys, polling while a document is processing
- A `fetch` stream reader for `/chat`, because it is a POST and `EventSource` only supports GET; uploads
  use XHR to report progress

## Getting started

```powershell
npm install
Copy-Item .env.local.example .env.local      # then fill in the values
npm run dev                                  # http://localhost:3000
```

The backend must be running, and its `BACKEND_CORS_ORIGINS` must include `http://localhost:3000`.

| Variable | Meaning |
|---|---|
| `NEXT_PUBLIC_API_BASE_URL` | API address, including `/api/v1` |
| `NEXT_PUBLIC_SUPABASE_URL` | Supabase project URL |
| `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` | Publishable key; never the secret one |

The Content Security Policy in `next.config.mjs` is built from the two URLs, so a new outside service has
to be added there and the app rebuilt.

## Checks

```powershell
npx tsc --noEmit
npm run lint
npm run build
```

There are no automated tests.

## Layout

```
app/                  layout, / (marketing or app), login, auth callback, 404
components/
  app-shell, top-bar, sidebar*, view-tabs, user-menu     the signed-in frame
  chat-view, chat-empty-state, message, markdown-answer, sources-list
  documents-view, document-list, upload-*, ingestion-progress, delete-document-dialog
  api-keys-dialog
  marketing-landing, marketing/                          the public page
  ui/                                                    shadcn/ui
hooks/                documents, chat, uploads, API keys, sign-in, API health
lib/                  API client, SSE reader, citations, safe links, types, copy
  supabase/           browser and server clients
middleware.ts         refreshes the session; /app redirects to /
```

## Notes

- Up to six recent messages go with each question, so follow-ups work. Conversations aren't stored: a
  refresh starts over.
- **Research** turns on the agent, whose steps are shown live.
- The scope menu limits a question to one document.
- Answers never load images, and a link shows its real host when the text doesn't.
