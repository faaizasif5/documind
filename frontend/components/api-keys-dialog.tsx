"use client";

import { Check, Copy, KeyRound, Loader2 } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { useApiKeys, useCreateApiKey, useRevokeApiKey } from "@/hooks/use-api-keys";
import { ApiError } from "@/lib/api";
import type { ApiKey, CreatedApiKey } from "@/lib/types";

const MAX_NAME_LENGTH = 80;

function errorMessage(error: unknown, fallback: string): string {
  return error instanceof ApiError ? error.message : fallback;
}

function formatDate(iso: string): string {
  return new Date(iso).toLocaleDateString(undefined, { dateStyle: "medium" });
}

function NewKey({ created, onDone }: { created: CreatedApiKey; onDone: () => void }) {
  const [copied, setCopied] = useState(false);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(created.key);
      setCopied(true);
    } catch {
      toast.error("Could not copy. Select the key and copy it yourself.");
    }
  };

  return (
    <div className="space-y-3">
      <p className="text-sm">
        Copy <span className="font-medium">{created.name}</span> now. For security, it
        won&apos;t be shown again.
      </p>
      <div className="flex items-center gap-2">
        <Input
          readOnly
          value={created.key}
          aria-label="New API key"
          autoComplete="off"
          className="font-mono text-xs md:text-xs"
          onFocus={(event) => event.currentTarget.select()}
        />
        <Button variant="outline" className="shrink-0" onClick={() => void copy()}>
          {copied ? <Check className="size-4" /> : <Copy className="size-4" />}
          {copied ? "Copied" : "Copy"}
        </Button>
      </div>
      <Button className="w-full" onClick={onDone}>
        Done
      </Button>
    </div>
  );
}

function KeyRow({ apiKey }: { apiKey: ApiKey }) {
  const revoke = useRevokeApiKey();
  const [confirming, setConfirming] = useState(false);

  return (
    <li className="flex flex-wrap items-center gap-3 rounded-xl border p-3">
      <KeyRound className="size-4 shrink-0 text-muted-foreground" />
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-medium">{apiKey.name}</p>
        <p className="text-xs text-muted-foreground">
          <span className="font-mono">{apiKey.prefix}…</span> · Created{" "}
          {formatDate(apiKey.created_at)} ·{" "}
          {apiKey.last_used_at ? `Last used ${formatDate(apiKey.last_used_at)}` : "Never used"}
        </p>
      </div>
      {confirming ? (
        <div className="flex shrink-0 gap-1">
          <Button
            variant="ghost"
            size="sm"
            disabled={revoke.isPending}
            onClick={() => setConfirming(false)}
          >
            Cancel
          </Button>
          <Button
            variant="destructive"
            size="sm"
            disabled={revoke.isPending}
            aria-label={`Confirm revoking ${apiKey.name}`}
            onClick={() =>
              revoke.mutate(apiKey.id, {
                onSuccess: () => toast.success(`Revoked "${apiKey.name}"`),
                onError: (error) => toast.error(errorMessage(error, "Could not revoke the key")),
              })
            }
          >
            {revoke.isPending && <Loader2 className="size-4 animate-spin" />}
            Revoke
          </Button>
        </div>
      ) : (
        <Button
          variant="ghost"
          size="sm"
          className="shrink-0"
          aria-label={`Revoke ${apiKey.name}`}
          onClick={() => setConfirming(true)}
        >
          Revoke
        </Button>
      )}
    </li>
  );
}

function KeyList() {
  const { data, isLoading, isError, error } = useApiKeys();

  if (isLoading) {
    return (
      <p className="flex items-center justify-center py-4 text-sm text-muted-foreground">
        <Loader2 className="mr-2 size-4 animate-spin" />
        Loading keys…
      </p>
    );
  }
  if (isError) {
    return (
      <p className="py-4 text-center text-sm text-destructive">
        {errorMessage(error, "Failed to load API keys")}
      </p>
    );
  }
  if (!data || data.length === 0) {
    return <p className="py-4 text-center text-sm text-muted-foreground">No API keys yet.</p>;
  }
  return (
    <ul className="space-y-2">
      {data.map((apiKey) => (
        <KeyRow key={apiKey.id} apiKey={apiKey} />
      ))}
    </ul>
  );
}

function ManageKeys({ onCreated }: { onCreated: (created: CreatedApiKey) => void }) {
  const create = useCreateApiKey();
  const [name, setName] = useState("");
  const trimmed = name.trim();

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!trimmed || create.isPending) {
      return;
    }
    create.mutate(trimmed, {
      onSuccess: onCreated,
      onError: (error) => toast.error(errorMessage(error, "Could not create the key")),
    });
  };

  return (
    <div className="space-y-4">
      <form onSubmit={submit} className="flex items-center gap-2">
        <Input
          value={name}
          maxLength={MAX_NAME_LENGTH}
          placeholder="Key name, e.g. Claude Code on my laptop"
          aria-label="Key name"
          onChange={(event) => setName(event.target.value)}
        />
        <Button type="submit" className="shrink-0" disabled={!trimmed || create.isPending}>
          {create.isPending && <Loader2 className="size-4 animate-spin" />}
          Create
        </Button>
      </form>
      <KeyList />
    </div>
  );
}

interface ApiKeysDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function ApiKeysDialog({ open, onOpenChange }: ApiKeysDialogProps) {
  const [created, setCreated] = useState<CreatedApiKey | null>(null);

  const changeOpen = (next: boolean) => {
    if (!next) {
      setCreated(null);
    }
    onOpenChange(next);
  };

  // The key can't be shown again, so a stray click or Escape must not lose it.
  const keepOpenWhileShowingKey = (event: Event) => {
    if (created) {
      event.preventDefault();
    }
  };

  return (
    <Dialog open={open} onOpenChange={changeOpen}>
      <DialogContent
        onInteractOutside={keepOpenWhileShowingKey}
        onEscapeKeyDown={keepOpenWhileShowingKey}
      >
        <DialogHeader>
          <DialogTitle>API keys</DialogTitle>
          <DialogDescription>
            Let tools such as Claude Code list, search and read your documents. Keys can&apos;t
            upload, delete or chat.
          </DialogDescription>
        </DialogHeader>
        {created ? (
          <NewKey created={created} onDone={() => setCreated(null)} />
        ) : (
          <ManageKeys onCreated={setCreated} />
        )}
      </DialogContent>
    </Dialog>
  );
}
