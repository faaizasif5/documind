"use client";

import { Loader2 } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { useDeleteDocument } from "@/hooks/use-documents";
import { ApiError } from "@/lib/api";
import type { DocumentResponse } from "@/lib/types";

interface DeleteDocumentDialogProps {
  document: DocumentResponse;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function DeleteDocumentDialog({
  document,
  open,
  onOpenChange,
}: DeleteDocumentDialogProps) {
  const remove = useDeleteDocument();

  return (
    <Dialog open={open} onOpenChange={(next) => !remove.isPending && onOpenChange(next)}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>Delete this document?</DialogTitle>
          <DialogDescription className="break-words">
            &ldquo;{document.filename}&rdquo; and its searchable text will be permanently
            deleted. This can&apos;t be undone.
          </DialogDescription>
        </DialogHeader>
        <div className="flex justify-end gap-2">
          <Button
            variant="outline"
            disabled={remove.isPending}
            onClick={() => onOpenChange(false)}
          >
            Cancel
          </Button>
          <Button
            variant="destructive"
            disabled={remove.isPending}
            onClick={() =>
              remove.mutate(document.id, {
                onSuccess: () => {
                  onOpenChange(false);
                  toast.success(`Deleted "${document.filename}"`);
                },
                onError: (error) =>
                  toast.error(error instanceof ApiError ? error.message : "Delete failed"),
              })
            }
          >
            {remove.isPending && <Loader2 className="size-4 animate-spin" />}
            Delete
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
