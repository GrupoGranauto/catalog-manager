"use client";

import { ImagePlus, Trash2 } from "lucide-react";
import Image from "next/image";
import { useEffect, useRef, useState, type ChangeEvent, type FormEvent } from "react";

import ConfirmDialog from "@/components/ui/ConfirmDialog";
import SectionCard from "@/components/ui/SectionCard";
import { btnDanger, btnPrimary, btnSecondary } from "@/components/ui/buttons";
import { parseApiError } from "@/lib/accessAdmin";
import { authFetch } from "@/lib/authFetch";
import { LOGO_ACCEPT, announceLogoChanged, bindLogoObjectUrl, logoUrl, validateLogoFile, type BoundLogo } from "@/lib/organizationLogo";
import { useOrganizationLogo } from "@/lib/useOrganizationLogo";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Seccion «Logo de la organización». Solo se dibuja para quien recibe la metadata administrativa de la organizacion (la decide el backend); el backend vuelve a comprobar el permiso
// en cada peticion. El logo se ve con object-fit: contain; no hay recorte ni editor.
export default function OrganizationLogoManager({ organizationId, organizationName }: { organizationId: string; organizationName?: string }) {
  const current = useOrganizationLogo(organizationId);

  const inputRef = useRef<HTMLInputElement>(null);
  // Archivo elegido y su vista previa (antes de subirlo). La URL de objeto se crea al elegir y se revoca al cambiar de archivo, cancelar, subir o desmontar.
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<string | null>(null);
  const boundRef = useRef<BoundLogo | null>(null);
  const [removing, setRemoving] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => () => boundRef.current?.release(), []);

  function select(next: File | null) {
    boundRef.current?.release();
    boundRef.current = next ? bindLogoObjectUrl(next) : null;

    setFile(next);
    setPreview(boundRef.current?.url ?? null);
  }

  function handleSelect(event: ChangeEvent<HTMLInputElement>) {
    const selected = event.target.files?.[0] ?? null;

    setNotice(null);

    const problem = selected ? validateLogoFile(selected) : null;

    if (problem) {
      setError(problem);
      select(null);

      return;
    }

    setError(null);
    select(selected);
  }

  function reset() {
    select(null);

    if (inputRef.current) {
      inputRef.current.value = "";
    }
  }

  async function handleUpload(event: FormEvent) {
    event.preventDefault();

    if (!file) {
      return;
    }

    setBusy(true);
    setError(null);
    setNotice(null);

    try {
      const form = new FormData();

      form.append("file", file);

      const response = await authFetch(logoUrl(API_URL, organizationId), { method: "PUT", body: form });

      if (!response.ok) {
        const data = await response.json().catch(() => null);

        setError(parseApiError(response.status, data, "No fue posible guardar el logo de la organización.").message);

        return;
      }

      announceLogoChanged(organizationId);
      reset();
      setNotice("Logo actualizado.");
    } catch {
      setError("No se pudo conectar con el servidor.");
    } finally {
      setBusy(false);
    }
  }

  async function handleRemove() {
    setRemoving(false);
    setBusy(true);
    setError(null);
    setNotice(null);

    try {
      const response = await authFetch(logoUrl(API_URL, organizationId), { method: "DELETE" });

      if (!response.ok) {
        const data = await response.json().catch(() => null);

        setError(parseApiError(response.status, data, "No fue posible quitar el logo de la organización.").message);

        return;
      }

      announceLogoChanged(organizationId);
      reset();
      setNotice("Logo quitado. Se usa el logo de Catalog Manager.");
    } catch {
      setError("No se pudo conectar con el servidor.");
    } finally {
      setBusy(false);
    }
  }

  const hasLogo = current.kind === "organization";

  return (
    <SectionCard
      title="Logo de la organización"
      description="Se muestra en la esquina superior izquierda al trabajar dentro de esta organización. Sin logo se usa el de Catalog Manager. PNG, JPG o WEBP, hasta 2 MB."
    >
      <div className="space-y-4">
        <div className="flex flex-wrap items-center gap-6">
          <div>
            <p className="mb-1 text-xs font-medium uppercase tracking-wide text-muted">{file ? "Nuevo logo" : "Logo actual"}</p>

            <div className="flex h-20 w-48 items-center justify-center rounded-lg border border-line bg-white p-2">
              {preview || hasLogo ? (
                <Image
                  src={preview ?? (current.kind === "organization" ? current.url : "")}
                  alt={organizationName ? `Logo de ${organizationName}` : "Logo de la organización"}
                  width={176}
                  height={64}
                  unoptimized
                  className="h-full w-full object-contain"
                />
              ) : (
                <span className="text-center text-xs text-muted">Sin logo propio: se usa el de Catalog Manager</span>
              )}
            </div>
          </div>
        </div>

        <form onSubmit={handleUpload} className="flex flex-wrap items-center gap-3">
          <input
            ref={inputRef}
            type="file"
            accept={LOGO_ACCEPT}
            onChange={handleSelect}
            aria-label="Archivo del logo"
            className="max-w-xs text-sm text-ink file:mr-3 file:rounded-lg file:border-0 file:bg-primary-soft file:px-3 file:py-2 file:text-sm file:font-medium file:text-primary"
          />

          <button type="submit" disabled={busy || !file} className={btnPrimary}>
            <ImagePlus className="h-4 w-4" aria-hidden="true" />
            {hasLogo ? "Cambiar logo" : "Subir logo"}
          </button>

          {file && (
            <button type="button" onClick={reset} disabled={busy} className={btnSecondary}>
              Cancelar
            </button>
          )}

          {hasLogo && !file && (
            <button type="button" onClick={() => setRemoving(true)} disabled={busy} className={btnDanger}>
              <Trash2 className="h-4 w-4" aria-hidden="true" />
              Quitar logo
            </button>
          )}
        </form>

        {error && <p role="alert" className="rounded-lg bg-danger-soft px-3 py-2 text-sm text-danger">{error}</p>}
        {notice && <p role="status" className="text-sm text-muted">{notice}</p>}
      </div>

      <ConfirmDialog
        open={removing}
        title="Quitar logo"
        description="¿Quitar el logo de la organización? Se volverá a mostrar el logo de Catalog Manager. Podrás subir otro cuando quieras."
        confirmLabel="Quitar logo"
        onConfirm={() => void handleRemove()}
        onCancel={() => setRemoving(false)}
      />
    </SectionCard>
  );
}
