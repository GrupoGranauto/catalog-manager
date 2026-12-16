"use client";

import { useState, type ChangeEvent } from "react";

import Alert from "@/components/ui/Alert";
import UploadZone from "@/components/ui/UploadZone";
import UserAvatar from "@/components/ui/UserAvatar";
import { PHOTO_ACCEPT, PHOTO_HINT, photoProblem, readAsDataUrl } from "@/lib/profile";

interface PhotoFieldProps {
  id: string;
  // Fotografia que se guardaria ahora mismo (`data:` recien elegida o `blob:` guardada), o null sin foto.
  value: string | null;
  onChange: (value: string | null) => void;
  disabled?: boolean;
  // false: no se ofrece «Quitar foto» (p. ej. la foto ya guardada de otra persona, que es obligatoria).
  removable?: boolean;
  // Columna compacta (Mi perfil): avatar grande arriba y zona de carga debajo.
  stacked?: boolean;
}

// Fotografia de perfil: vista previa redonda (el recorte centrado lo hace el backend) + zona de carga del sistema + «Quitar foto».
export default function PhotoField({ id, value, onChange, disabled, stacked, removable = true }: PhotoFieldProps) {
  const [problem, setProblem] = useState<string | null>(null);
  // Cambia al quitar la foto para vaciar el input de archivo.
  const [version, setVersion] = useState(0);

  async function handleFile(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];

    if (!file) {
      return;
    }

    const found = photoProblem(file);
    setProblem(found);

    if (!found) {
      onChange(await readAsDataUrl(file));
    }
  }

  return (
    <div className="space-y-2">
      <div className={stacked ? "flex flex-col items-center gap-3" : "flex items-center gap-3"}>
        <UserAvatar photo={value} className={stacked ? "h-24 w-24" : "h-14 w-14"} />

        <div className={stacked ? "w-full" : "min-w-0 flex-1"}>
          <UploadZone key={version} id={id} name={id} accept={PHOTO_ACCEPT} compact disabled={disabled} title="Elegir fotografía" hint={PHOTO_HINT} onChange={handleFile} />
        </div>
      </div>

      {value && removable && (
        <button
          type="button"
          disabled={disabled}
          onClick={() => {
            onChange(null);
            setProblem(null);
            setVersion((previous) => previous + 1);
          }}
          className="text-sm font-medium text-primary underline-offset-2 hover:underline"
        >
          Quitar foto
        </button>
      )}

      {problem && <Alert tone="danger">{problem}</Alert>}
    </div>
  );
}
