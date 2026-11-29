export type DocumentStatus = "processing" | "ready" | "failed";

export interface DocumentResponse {
  id: string;
  filename: string;
  file_size: number;
  page_count: number;
  status: DocumentStatus;
  /** Chunks embedded and stored so far. */
  processed_chunks: number;
  /** Null until the PDF has been chunked. */
  total_chunks: number | null;
  /** User-safe failure reason when status is "failed". */
  error_message: string | null;
  created_at: string;
}

export interface Source {
  /** Matches the inline [Source N] marker in the answer text. */
  number: number;
  document_id: string;
  filename: string;
  page_number: number;
}

export interface ChatTurn {
  role: "user" | "assistant";
  content: string;
}

/** "agent" researches with tools before answering; "auto" only for multi-part questions. */
export type ChatMode = "simple" | "agent" | "auto";

export interface ChatRequest {
  question: string;
  top_k?: number;
  document_id?: string | null;
  history?: ChatTurn[];
  mode?: ChatMode;
}

/** One tool call made by research mode, e.g. "Reading D1 page 12". */
export interface AgentStep {
  tool: string;
  description: string;
}

/** A personal read-only API key. The secret itself is never returned again. */
export interface ApiKey {
  id: string;
  name: string;
  /** Start of the key, to tell keys apart. */
  prefix: string;
  created_at: string;
  last_used_at: string | null;
}

export interface CreatedApiKey extends ApiKey {
  key: string;
}

export interface FieldError {
  field: string;
  message: string;
}

export interface ApiErrorBody {
  error: {
    code: string;
    message: string;
    details?: FieldError[] | null;
  };
}
