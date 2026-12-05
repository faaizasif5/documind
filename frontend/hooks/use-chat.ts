"use client";

import {
  createContext,
  createElement,
  useCallback,
  useContext,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

import { ApiError } from "@/lib/api";
import { streamChat } from "@/lib/sse";
import { TextPacer } from "@/lib/text-pacer";
import type { AgentStep, ChatMode, ChatTurn, Source } from "@/lib/types";

export interface ChatPrompt {
  question: string;
  documentId: string | null;
  history?: ChatTurn[];
  mode?: ChatMode;
}

// Must not exceed ChatRequest.history max_length (6) on the backend, or chat returns 422.
const HISTORY_TURNS = 6;
const HISTORY_TURN_CHARS = 1500;

function recentHistory(messages: ChatMessage[]): ChatTurn[] {
  return messages
    .filter((message) => !message.streaming && !message.error && message.content.trim())
    .slice(-HISTORY_TURNS)
    .map((message) => ({
      role: message.role,
      content: message.content.slice(0, HISTORY_TURN_CHARS),
    }));
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  sources: Source[];
  /** True once the answer's final source list has arrived. */
  sourcesReceived: boolean;
  /** Research-mode tool calls, in order; empty for simple answers. */
  steps: AgentStep[];
  error: string | null;
  streaming: boolean;
  createdAt: number;
  /** Present on assistant messages so the answer can be regenerated. */
  prompt?: ChatPrompt;
}

interface ChatContextValue {
  messages: ChatMessage[];
  isStreaming: boolean;
  send: (question: string, prompt?: Partial<ChatPrompt>) => Promise<void>;
  regenerate: (assistantId: string) => Promise<void>;
  stop: () => void;
  clear: () => void;
}

const ChatContext = createContext<ChatContextValue | null>(null);

function createId(): string {
  return globalThis.crypto?.randomUUID?.() ?? Math.random().toString(36).slice(2);
}

/** Holds the transcript above the view switcher so navigation doesn't discard it. */
export function ChatProvider({ children }: { children: ReactNode }) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [isStreaming, setIsStreaming] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const pacerRef = useRef<TextPacer | null>(null);

  const patchMessage = useCallback(
    (id: string, patch: (message: ChatMessage) => ChatMessage) => {
      setMessages((prev) =>
        prev.map((message) => (message.id === id ? patch(message) : message)),
      );
    },
    [],
  );

  const runStream = useCallback(
    async (assistantId: string, prompt: ChatPrompt) => {
      const controller = new AbortController();
      abortRef.current = controller;
      const pacer = new TextPacer((text) =>
        patchMessage(assistantId, (message) => ({
          ...message,
          content: message.content + text,
        })),
      );
      pacerRef.current = pacer;
      setIsStreaming(true);

      try {
        await streamChat(
          {
            question: prompt.question,
            document_id: prompt.documentId,
            history: prompt.history ?? [],
            mode: prompt.mode ?? "simple",
          },
          {
            onToken: (text) => pacer.push(text),
            onSources: (sources) =>
              patchMessage(assistantId, (message) => ({
                ...message,
                sources,
                sourcesReceived: true,
              })),
            onStep: (step) =>
              patchMessage(assistantId, (message) => ({
                ...message,
                steps: [...message.steps, step],
              })),
            onError: (errorMessage) =>
              patchMessage(assistantId, (message) => ({
                ...message,
                error: errorMessage,
              })),
          },
          controller.signal,
        );
        await pacer.finish();
        patchMessage(assistantId, (message) => ({ ...message, streaming: false }));
      } catch (error) {
        pacer.flush();
        const text = controller.signal.aborted
          ? "Stopped."
          : error instanceof ApiError
            ? error.message
            : "Something went wrong while answering.";
        patchMessage(assistantId, (message) => ({
          ...message,
          streaming: false,
          error: message.error ?? text,
        }));
      } finally {
        setIsStreaming(false);
        abortRef.current = null;
        if (pacerRef.current === pacer) {
          pacerRef.current = null;
        }
      }
    },
    [patchMessage],
  );

  const send = useCallback(
    async (question: string, options: Partial<ChatPrompt> = {}) => {
      const trimmed = question.trim();
      if (!trimmed || isStreaming) {
        return;
      }

      const prompt: ChatPrompt = {
        question: trimmed,
        documentId: options.documentId ?? null,
        history: recentHistory(messages),
        mode: options.mode ?? "simple",
      };
      const assistantId = createId();
      const now = Date.now();

      setMessages((prev) => [
        ...prev,
        {
          id: createId(),
          role: "user",
          content: trimmed,
          sources: [],
          sourcesReceived: false,
          steps: [],
          error: null,
          streaming: false,
          createdAt: now,
        },
        {
          id: assistantId,
          role: "assistant",
          content: "",
          sources: [],
          sourcesReceived: false,
          steps: [],
          error: null,
          streaming: true,
          createdAt: now,
          prompt,
        },
      ]);

      await runStream(assistantId, prompt);
    },
    [isStreaming, messages, runStream],
  );

  const regenerate = useCallback(
    async (assistantId: string) => {
      if (isStreaming) {
        return;
      }
      const target = messages.find((message) => message.id === assistantId);
      if (!target?.prompt) {
        return;
      }

      patchMessage(assistantId, (message) => ({
        ...message,
        content: "",
        sources: [],
        sourcesReceived: false,
        steps: [],
        error: null,
        streaming: true,
        createdAt: Date.now(),
      }));

      await runStream(assistantId, target.prompt);
    },
    [isStreaming, messages, patchMessage, runStream],
  );

  const stop = useCallback(() => {
    abortRef.current?.abort();
    pacerRef.current?.flush();
  }, []);

  const clear = useCallback(() => {
    abortRef.current?.abort();
    pacerRef.current?.cancel();
    setMessages([]);
  }, []);

  const value = useMemo<ChatContextValue>(
    () => ({ messages, isStreaming, send, regenerate, stop, clear }),
    [messages, isStreaming, send, regenerate, stop, clear],
  );

  return createElement(ChatContext.Provider, { value }, children);
}

export function useChat(): ChatContextValue {
  const context = useContext(ChatContext);
  if (!context) {
    throw new Error("useChat must be used within a ChatProvider");
  }
  return context;
}
