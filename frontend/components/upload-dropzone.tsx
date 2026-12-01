"use client";

import { Loader2, UploadCloud } from "lucide-react";

import { UploadProgress } from "@/components/upload-progress";
import { useUpload } from "@/hooks/use-upload";
import { cn } from "@/lib/utils";

export function UploadDropzone() {
  const { getRootProps, getInputProps, isDragActive, isPending, progress, maxBytes } =
    useUpload({ enableDrag: true });

  return (
    <div
      {...getRootProps({ role: "button", "aria-label": "Upload a PDF" })}
      className={cn(
        "flex cursor-pointer flex-col items-center justify-center rounded-xl border border-dashed px-6 py-10 text-center transition-colors",
        isDragActive ? "border-primary bg-accent" : "border-border hover:bg-accent/50",
        isPending && "pointer-events-none opacity-60",
      )}
    >
      <input {...getInputProps()} />
      <div className="flex size-11 items-center justify-center rounded-full bg-accent text-primary">
        {isPending ? (
          <Loader2 className="size-5 animate-spin" />
        ) : (
          <UploadCloud className="size-5" />
        )}
      </div>
      <p className="mt-3 text-sm font-medium">
        {isDragActive ? "Drop the PDF here" : "Drag a PDF here, or click to browse"}
      </p>
      <p className="mt-1 text-xs text-muted-foreground">
        PDF only · up to {Math.round(maxBytes / (1024 * 1024))} MB
      </p>
      {isPending && <UploadProgress percent={progress} className="mt-4 w-full max-w-xs" />}
    </div>
  );
}
