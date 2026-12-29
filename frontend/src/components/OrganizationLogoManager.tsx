"use client";

import { ImagePlus, Trash2 } from "lucide-react";
import { useEffect, useRef, useState, type ChangeEvent, type FormEvent } from "react";

import ConfirmDialog from "@/components/ui/ConfirmDialog";
import OrganizationLogoSurface from "@/components/ui/OrganizationLogoSurface";
import Card from "@/components/ui/Card";
import SectionCard from "@/components/ui/SectionCard";
import LoadingButton from "@/components/ui/LoadingButton";
import UnsavedChangesDialog from "@/components/ui/UnsavedChangesDialog";
import { btnDanger, btnSecondary } from "@/components/ui/buttons";
import { parseApiError } from "@/lib/accessAdmin";
import { authFetch } from "@/lib/authFetch";
import { LOGO_ACCEPT, announceLogoChanged, bindLogoObjectUrl, logoUrl, rememberLogoState, validateLogoFile, type BoundLogo } from "@/lib/organizationLogo";
import { useOrganizationLogo } from "@/lib/useOrganizationLogo";
import { useSubmitGuard } from "@/lib/useGuardedAction";
import { useUnsavedChanges } from "@/lib/useUnsavedChanges";
import Alert from "@/components/ui/Alert";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Seccion «Logo de la organización». Solo se dibuja para quien recibe la metadata administrativa de la organizacion (la decide el backend); el backend vuelve a comprobar el permiso
// en cada peticion. El logo se ve con object-fit: contain; no hay recorte ni editor.
export default function OrganizationLogoManager({ organizationId, organizationName, listedLogo }: { organizationId: string; organizationName?: string; listedLogo?: boolean }) {
  const current = useOrganizationLogo(organizationId, listedLogo);

  const inputRef = useRef<HTMLInputElement>(null);
  // Archivo elegido y su vista previa (antes de subirlo). La URL de objeto se crea al elegir y se revoca al cambiar de archivo, cancelar, subir o desmontar.
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<string | null>(null);
  const boundRef = useRef<BoundLogo | null>(null);
  const [removing, setRemoving] = useState(false);
  const [busy, setBusy] = useState(false);
  const submitGuard = useSubmitGuard();
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => () => boundRef.current?.release(), []);

  // D1: un logo elegido y sin subir se pierde al salir.
  const unsaved = useUnsavedChanges({ dirty: file !== null, busy });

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

    if (!submitGuard.tryStart()) {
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

      rememberLogoState(organizationId, true);
      announceLogoChanged(organizationId);
      reset();
      setNotice("Logo actualizado.");
    } catch {
      setError("No se pudo conectar con el servidor.");
    } finally {
      submitGuard.finish();
      setBusy(false);
    }
  }

  async function handleRemove() {
    // El dialogo sigue abierto con el loader hasta la respuesta del backend; se cierra al terminar (con error queda el mensaje real en la pantalla).
    if (!submitGuard.tryStart()) {
      return;
    }

    setBusy(true);
    setError(null);
    setNotice(null);

    try {
      const response = await authFetch(logoUrl(API_URL, organizationId), { method: "DELETE" });

      if (!response.ok) {
        const data = await response.json().catch(() => null);

        setError(parseApiError(response.status, data, "No fue posible eliminar el logo de la organización.").message);

        return;
      }

      rememberLogoState(organizationId, false);
      announceLogoChanged(organizationId);
      reset();
      setNotice("Logo eliminado. Se usa el logo de Catalog Manager.");
    } catch {
      setError("No se pudo conectar con el servidor.");
    } finally {
      submitGuard.finish();
      setBusy(false);
      setRemoving(false);
    }
  }

  const hasLogo = current.kind === "organization";

  return (
    <Card>
      <SectionCard
        title="Logo de la organización"
        description="Personaliza la identidad visual. Se muestra en la esquina superior izquierda al trabajar dentro de esta organización. PNG, JPG o WEBP, hasta 2 MB."
      >
        <UnsavedChangesDialog {...unsaved.dialog} />
        <div className="space-y-4">
          {preview || hasLogo ? (
            <div className="space-y-2">
              <div className="flex flex-wrap gap-4">
                <div>
                  <p className="mb-1 text-xs font-medium uppercase tracking-wide text-muted">{file ? "Nuevo logo" : "Logo actual"}</p>

                  <OrganizationLogoSurface
                    src={preview ?? (current.kind === "organization" ? current.url : "")}
                    alt={organizationName ? `Logo de ${organizationName}` : "Logo de la organización"}
                    variant="preview"
                  />
                </div>

                <div>
                  <p className="mb-1 text-xs font-medium uppercase tracking-wide text-muted">En el menú lateral</p>

                  {/* Mismo fondo y mismo dibujo que el menú lateral: lo que se ve aquí es lo que se verá allí. */}
                  <span className="flex h-20 w-48 items-center justify-center rounded-lg bg-sidebar-gradient">
                    <OrganizationLogoSurface
                      src={preview ?? (current.kind === "organization" ? current.url : "")}
                      alt="Vista previa del logo en el menú lateral"
                      variant="menu-preview"
                    />
                  </span>
                </div>
              </div>

              <p className="text-xs text-muted">
                Sobre el menú, un logo de un solo color con fondo transparente se muestra en blanco; con varios colores, con sus colores sobre una placa blanca; sin transparencia o si es un bloque macizo, con sus colores. El archivo no se modifica.
              </p>
            </div>
          ) : (
            <p className="text-sm text-muted">Actualmente se utiliza el logo predeterminado de Catalog Manager.</p>
          )}

          <form onSubmit={handleUpload} className="flex flex-wrap items-center gap-3">
            <input
              ref={inputRef}
              type="file"
              accept={LOGO_ACCEPT}
              onChange={handleSelect}
              aria-label="Archivo del logo"
              className="max-w-xs text-sm text-ink file:mr-3 file:rounded-md file:border-0 file:bg-primary-soft file:px-3 file:py-2 file:text-sm file:font-medium file:text-primary"
            />

            {file && (
              <>
                <LoadingButton type="submit" loading={busy && !removing} loadingLabel="Subiendo logo...">
                  <ImagePlus className="h-4 w-4" aria-hidden="true" />
                  {hasLogo ? "Reemplazar logo" : "Subir logo"}
                </LoadingButton>

                <button type="button" onClick={reset} disabled={busy} className={btnSecondary}>
                  Cancelar
                </button>
              </>
            )}

            {hasLogo && !file && (
              <button type="button" onClick={() => setRemoving(true)} disabled={busy} className={`${btnDanger} sm:ml-auto`}>
                <Trash2 className="h-4 w-4" aria-hidden="true" />
                Eliminar logo
              </button>
            )}
          </form>

          {error && <Alert tone="danger">{error}</Alert>}
          {notice && <p role="status" className="text-sm text-muted">{notice}</p>}
        </div>

        <ConfirmDialog
          open={removing}
          title="Eliminar logo"
          description="La organización volverá a utilizar el logo predeterminado de Catalog Manager. Podrás subir otro cuando quieras."
          confirmLabel="Eliminar logo"
          confirmIcon={<Trash2 className="h-4 w-4" aria-hidden="true" />}
          loading={busy && removing}
          loadingLabel="Eliminando logo..."
          onConfirm={() => void handleRemove()}
          onCancel={() => setRemoving(false)}
        />
      </SectionCard>
    </Card>
  );
}
