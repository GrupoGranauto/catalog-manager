"use client";

import { CameraOff } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { authFetch } from "@/lib/authFetch";
import { loadPhoto } from "@/lib/photoQueue";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

type State = { kind: "waiting" } | { kind: "ready"; url: string } | { kind: "missing" } | { kind: "error" };

// Un fallo al pedirla se dice con texto: no es lo mismo que no tener foto.
const MESSAGES = { waiting: "Cargando…", error: "No disponible" };

// Imagen predeterminada: la fila no tiene nombre de imagen o el archivo no esta.
function NoPhoto({ label }: { label: string }) {
  return (
    <span role="img" aria-label={label} className="inline-flex h-10 w-14 items-center justify-center rounded border border-danger-border bg-surface text-muted">
      <CameraOff className="h-4 w-4" aria-hidden="true" />
    </span>
  );
}

// Miniatura de la foto al inicio de cada registro. Solo se pide cuando la fila se ve, de pocas en pocas, y una vez por archivo (varias filas pueden compartirlo).
export default function RecordThumbnail({ catalogId, registroId, fieldName, filename }: { catalogId: string; registroId: string; fieldName: string; filename: string }) {
  const holder = useRef<HTMLSpanElement>(null);
  const [visible, setVisible] = useState(false);
  const key = `${catalogId}/${fieldName}/${filename}`;
  // La respuesta se guarda con la clave que la pidio: si cambia la foto, la anterior deja de mostrarse.
  const [loaded, setLoaded] = useState<{ key: string; state: State } | null>(null);
  const state: State = loaded?.key === key ? loaded.state : { kind: "waiting" };

  useEffect(() => {
    const node = holder.current;

    if (!node || typeof IntersectionObserver === "undefined") {
      setVisible(true);
      return;
    }

    const observer = new IntersectionObserver(([entry]) => entry.isIntersecting && setVisible(true));

    observer.observe(node);

    return () => observer.disconnect();
  }, [filename]);

  useEffect(() => {
    if (!visible || !filename) return;

    let active = true;

    loadPhoto(key, () =>
      authFetch(`${API_URL}/images/catalogs/${catalogId}/records/${registroId}?field_name=${encodeURIComponent(fieldName)}`),
    ).then((result) => active && setLoaded({ key, state: result }));

    return () => {
      active = false;
    };
  }, [visible, key, catalogId, registroId, fieldName, filename]);

  if (!filename) {
    return (
      <span className="inline-flex" data-tooltip="Sin foto">
        <NoPhoto label="Sin foto" />
      </span>
    );
  }

  return (
    <span ref={holder} className="inline-flex h-10 w-14 items-center justify-center" data-tooltip={state.kind === "missing" ? `No encontrada: ${filename}` : filename}>
      {state.kind === "ready" ? (
        // eslint-disable-next-line @next/next/no-img-element
        <img src={state.url} alt={`Foto: ${filename}`} className="h-10 w-14 rounded border border-line object-contain" />
      ) : state.kind === "missing" ? (
        <NoPhoto label={`Foto no encontrada: ${filename}`} />
      ) : (
        <span className="text-xs text-muted">{MESSAGES[state.kind]}</span>
      )}
    </span>
  );
}
