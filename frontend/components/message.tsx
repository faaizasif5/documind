"use client";

import {
  AlertCircle,
  Check,
  ChevronRight,
  Copy,
  FileText,
  Info,
  List,
  Loader2,
  RotateCcw,
  Search,
  Sparkles,
} from "lucide-react";
import { useState } from "react";

import { MarkdownAnswer } from "@/components/markdown-answer";
import { SourcesList, sourceAnchorId } from "@/components/sources-list";
import { useChat, type ChatMessage } from "@/hooks/use-chat";
import { removeUnknownCitations } from "@/lib/citations";
import type { AgentStep } from "@/lib/types";

function formatTime(ms: number): string {
  return new Date(ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

const actionClass =
  "inline-flex items-center gap-1.5 rounded-md px-2 py-1 text-xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground disabled:opacity-50";

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);

  return (
    <button
      type="button"
      className={actionClass}
      onClick={() => {
        void navigator.clipboard?.writeText(text);
        setCopied(true);
        setTimeout(() => setCopied(false), 1500);
      }}
    >
      {copied ? <Check className="size-3.5" /> : <Copy className="size-3.5" />}
      {copied ? "Copied" : "Copy"}
    </button>
  );
}

function ThinkingDots() {
  return (
    <span className="flex gap-1 py-2">
      {[0, 150, 300].map((delay) => (
        <span
          key={delay}
          style={{ animationDelay: `${delay}ms` }}
          className="size-1.5 rounded-full bg-muted-foreground/70 motion-safe:animate-bounce"
        />
      ))}
    </span>
  );
}

const STEP_ICONS: Record<string, typeof Search> = {
  search_documents: Search,
  read_page: FileText,
  list_documents: List,
};

function StepList({ steps, activeIndex }: { steps: AgentStep[]; activeIndex: number | null }) {
  return (
    <ol className="space-y-1.5">
      {steps.map((step, index) => {
        const Icon =
          index === activeIndex ? Loader2 : (STEP_ICONS[step.tool] ?? Info);
        return (
          <li
            key={index}
            className="flex items-start gap-2 text-xs text-muted-foreground"
          >
            <Icon
              className={`mt-0.5 size-3.5 shrink-0 ${index === activeIndex ? "animate-spin" : ""}`}
            />
            <span className="break-words">{step.description}</span>
          </li>
        );
      })}
    </ol>
  );
}

/** Live while research runs; folds into a summary line once the answer starts. */
function AgentSteps({ message }: { message: ChatMessage }) {
  if (message.steps.length === 0) {
    return null;
  }
  const researching = message.streaming && !message.content;
  if (researching) {
    return (
      <div className="mb-3 rounded-lg border bg-muted/30 px-3 py-2">
        <StepList steps={message.steps} activeIndex={message.steps.length - 1} />
      </div>
    );
  }
  const count = message.steps.length;
  return (
    <details className="group/steps mb-3 text-xs text-muted-foreground">
      <summary className="inline-flex cursor-pointer list-none items-center gap-1 rounded-md px-1 py-0.5 hover:text-foreground">
        <ChevronRight className="size-3.5 transition-transform group-open/steps:rotate-90" />
        Researched in {count} {count === 1 ? "step" : "steps"}
      </summary>
      <div className="mt-2 border-l pl-3">
        <StepList steps={message.steps} activeIndex={null} />
      </div>
    </details>
  );
}

export function Message({ message }: { message: ChatMessage }) {
  const { regenerate, isStreaming } = useChat();
  const [highlighted, setHighlighted] = useState<number | null>(null);

  if (message.role === "user") {
    return (
      <div className="flex justify-end">
        <div className="max-w-[85%] rounded-2xl rounded-br-md bg-primary px-4 py-2.5 text-sm text-primary-foreground">
          <p className="whitespace-pre-wrap break-words leading-relaxed">
            {message.content}
          </p>
        </div>
      </div>
    );
  }

  const sourceNumbers = message.sources.map((source) => source.number);
  // Sources arrive after the text, so until then no citation can be called unknown.
  const { content, removed } = message.sourcesReceived
    ? removeUnknownCitations(message.content, sourceNumbers)
    : { content: message.content, removed: 0 };

  const showActions = !message.streaming && message.content.length > 0;
  const canRetry = !message.streaming && !message.content && message.error !== null;

  const focusSource = (sourceNumber: number) => {
    setHighlighted(sourceNumber);
    document
      .getElementById(sourceAnchorId(message.id, sourceNumber))
      ?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  };

  return (
    <div className="group/message">
      <div className="mb-2 flex items-center gap-2">
        <span className="grid size-6 place-items-center rounded-full bg-primary/10 text-primary">
          <Sparkles className="size-3.5" />
        </span>
        <span className="text-xs font-medium">DocuMind</span>
        <span className="text-xs text-muted-foreground">
          {formatTime(message.createdAt)}
        </span>
      </div>

      <AgentSteps message={message} />

      <div
        aria-live="polite"
        aria-busy={message.streaming}
        className="min-w-0 break-words"
      >
        {message.content ? (
          <MarkdownAnswer
            content={content}
            sourceNumbers={sourceNumbers}
            onCitationClick={focusSource}
          />
        ) : (
          message.streaming && message.steps.length === 0 && <ThinkingDots />
        )}
      </div>

      {message.error && (
        <p className="mt-2 flex items-start gap-1.5 rounded-lg bg-destructive/10 px-3 py-2 text-sm text-destructive">
          <AlertCircle className="mt-0.5 size-4 shrink-0" />
          {message.error}
        </p>
      )}

      {canRetry && (
        <button
          type="button"
          className={`${actionClass} mt-2`}
          disabled={isStreaming || !message.prompt}
          onClick={() => void regenerate(message.id)}
        >
          <RotateCcw className="size-3.5" />
          Try again
        </button>
      )}

      {removed > 0 && (
        <p className="mt-2 flex items-start gap-1.5 text-xs text-muted-foreground">
          <Info className="mt-0.5 size-3.5 shrink-0" />
          {removed === 1
            ? "Removed a citation to a source that doesn't exist."
            : `Removed ${removed} citations to sources that don't exist.`}
        </p>
      )}

      <SourcesList
        sources={message.sources}
        messageId={message.id}
        highlighted={highlighted}
      />

      {showActions && (
        <div className="mt-2 flex items-center gap-1">
          <CopyButton text={content} />
          <button
            type="button"
            className={actionClass}
            disabled={isStreaming || !message.prompt}
            onClick={() => void regenerate(message.id)}
          >
            <RotateCcw className="size-3.5" />
            Regenerate
          </button>
        </div>
      )}
    </div>
  );
}
