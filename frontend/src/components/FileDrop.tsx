import { useRef, useState } from "react";
import type { ReactNode } from "react";
import { Loader2, UploadCloud } from "lucide-react";

/** Click-or-drop file picker. Shows `busyLabel` while `busy`. */
export function FileDrop({
  accept,
  onFile,
  busy,
  busyLabel,
  title,
  hint,
  disabled,
}: {
  accept: string;
  onFile: (file: File) => void;
  busy: boolean;
  busyLabel: string;
  title: string;
  hint: ReactNode;
  disabled?: boolean;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const inactive = busy || disabled;

  return (
    <div
      role="button"
      tabIndex={0}
      onClick={() => !inactive && input.current?.click()}
      onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && !inactive && input.current?.click()}
      onDragOver={(e) => {
        e.preventDefault();
        if (!inactive) setOver(true);
      }}
      onDragLeave={() => setOver(false)}
      onDrop={(e) => {
        e.preventDefault();
        setOver(false);
        const file = e.dataTransfer.files[0];
        if (file && !inactive) onFile(file);
      }}
      className={`flex items-center gap-3 rounded-lg border-2 border-dashed px-4 py-3 transition ${
        inactive ? "cursor-not-allowed border-zinc-200 bg-zinc-50" : over ? "cursor-copy border-indigo-400 bg-indigo-50" : "cursor-pointer border-zinc-300 bg-surface hover:border-indigo-300"
      }`}
    >
      {busy ? <Loader2 className="size-5 shrink-0 animate-spin text-indigo-600" /> : <UploadCloud className="size-5 shrink-0 text-indigo-600" />}
      <div className="min-w-0">
        <p className="text-sm font-medium text-zinc-800">{busy ? busyLabel : title}</p>
        <p className="text-xs text-zinc-500">{hint}</p>
      </div>
      <input
        ref={input}
        type="file"
        accept={accept}
        className="hidden"
        onChange={(e) => {
          const file = e.target.files?.[0];
          if (file) onFile(file);
          e.target.value = "";
        }}
      />
    </div>
  );
}
