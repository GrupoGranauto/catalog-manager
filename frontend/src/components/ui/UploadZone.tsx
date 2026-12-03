"use client";

import { UploadCloud } from "lucide-react";
import { useEffect, useRef, useState, type ChangeEvent } from "react";

interface UploadZoneProps {
  id: string;
  name: string;
  accept?: string;
  required?: boolean;
  disabled?: boolean;
  title: string;
  hint?: string;
  // Muestra una miniatura cuando el archivo elegido es una imagen.
  preview?: boolean;
  // Variante compacta (opt-in): una fila con el icono a la izquierda y menos alto. Solo cambia la presentacion; el input, el arrastre y el envio son los mismos.
  compact?: boolean;
  onChange?: (event: ChangeEvent<HTMLInputElement>) => void;
}

function formatSize(bytes: number): string {
  if (bytes < 1024 * 1024) {
    return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  }

  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

// Zona de carga (clic o arrastrar). El <input type="file"> real sigue dentro
// del formulario con su mismo name/id/accept/required, así que el envío no cambia.
export default function UploadZone({
  id,
  name,
  accept,
  required,
  disabled,
  title,
  hint,
  preview = false,
  compact = false,
  onChange,
}: UploadZoneProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const previewUrlRef = useRef<string | null>(null);

  const [dragging, setDragging] = useState(false);
  const [file, setFile] = useState<{ name: string; size: number } | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);

  useEffect(() => {
    return () => {
      if (previewUrlRef.current) {
        URL.revokeObjectURL(previewUrlRef.current);
      }
    };
  }, []);

  function handleChange(event: ChangeEvent<HTMLInputElement>) {
    const selected = event.target.files?.[0] || null;

    if (previewUrlRef.current) {
      URL.revokeObjectURL(previewUrlRef.current);
      previewUrlRef.current = null;
    }

    if (selected && preview && selected.type.startsWith("image/")) {
      previewUrlRef.current = URL.createObjectURL(selected);
    }

    setPreviewUrl(previewUrlRef.current);
    setFile(selected ? { name: selected.name, size: selected.size } : null);

    onChange?.(event);
  }

  function handleDrop(event: React.DragEvent<HTMLLabelElement>) {
    event.preventDefault();
    setDragging(false);

    if (disabled || !inputRef.current) {
      return;
    }

    const files = event.dataTransfer.files;

    if (files.length > 0) {
      inputRef.current.files = files;
      inputRef.current.dispatchEvent(new Event("change", { bubbles: true }));
    }
  }

  return (
    <div>
      <input
        ref={inputRef}
        id={id}
        name={name}
        type="file"
        accept={accept}
        required={required}
        disabled={disabled}
        onChange={handleChange}
        className="peer sr-only"
      />

      <label
        htmlFor={id}
        onDragOver={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={handleDrop}
        className={`flex cursor-pointer rounded-lg border-2 border-dashed px-4 transition ${
          compact ? "flex-row items-center gap-3 py-3 text-left" : "flex-col items-center justify-center py-6 text-center"
        } peer-focus-visible:ring-2 peer-focus-visible:ring-primary/40 peer-disabled:cursor-not-allowed peer-disabled:opacity-60 ${
          dragging
            ? "border-primary bg-primary-soft"
            : "border-line bg-primary-soft/30 hover:border-primary/50 hover:bg-primary-soft/60"
        }`}
      >
        {previewUrl ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img
            src={previewUrl}
            alt="Vista previa de la imagen seleccionada"
            className="mb-3 max-h-40 rounded-lg object-contain"
          />
        ) : (
          <UploadCloud className={compact ? "h-5 w-5 shrink-0 text-primary" : "h-8 w-8 text-primary"} aria-hidden="true" />
        )}

        <span className={compact ? "flex min-w-0 flex-col" : "contents"}>
        {file ? (
          <>
            <span className={`${compact ? "" : "mt-2 "}max-w-full truncate text-sm font-semibold text-ink`}>
              {file.name}
            </span>

            <span className="mt-0.5 text-xs text-muted">
              {formatSize(file.size)} · haz clic o arrastra para cambiarlo
            </span>
          </>
        ) : (
          <>
            <span className={`${compact ? "" : "mt-2 "}text-sm font-semibold text-primary`}>
              {title}
            </span>

            {hint && <span className="mt-0.5 text-xs text-muted">{hint}</span>}
          </>
        )}
        </span>
      </label>
    </div>
  );
}
