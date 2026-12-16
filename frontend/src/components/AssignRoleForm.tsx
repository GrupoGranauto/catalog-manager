"use client";

import { UserPlus } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { FormEvent, useRef, useState } from "react";

import FormField, { inputClass } from "@/components/ui/FormField";
import LoadingButton from "@/components/ui/LoadingButton";
import { parseApiError } from "@/lib/accessAdmin";
import { authFetch } from "@/lib/authFetch";
import { useSubmitGuard } from "@/lib/useGuardedAction";
import Alert from "@/components/ui/Alert";
import UnsavedChangesDialog from "@/components/ui/UnsavedChangesDialog";
import { useFormDirty, useUnsavedChanges } from "@/lib/useUnsavedChanges";

interface AssignRoleFormProps {
  organizationId: string;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Esta página solo concede ADMIN. VIEWER y EDITOR necesitan catálogos y se conceden desde Accesos (un solo modelo de concesión).
const ROLES = ["ADMIN"];

export default function AssignRoleForm({
  organizationId,
}: AssignRoleFormProps) {
  const router = useRouter();

  const [saving, setSaving] = useState(false);
  const submitGuard = useSubmitGuard();
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const formRef = useRef<HTMLFormElement>(null);
  const formDirty = useFormDirty(formRef);
  const unsaved = useUnsavedChanges({ dirty: formDirty.dirty, busy: saving });

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();

    if (!submitGuard.tryStart()) {
      return;
    }

    setSaving(true);
    setError(null);
    setNotice(null);

    try {
      const form = event.currentTarget;
      const formData = new FormData(form);

      const payload = {
        email: String(formData.get("email") || "").trim(),
        rol: String(formData.get("rol") || "ADMIN"),
      };

      const response = await authFetch(
        `${API_URL}/users/organizations/${organizationId}/roles`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        }
      );

      if (!response.ok) {
        const errorData = await response.json().catch(() => null);

        throw new Error(
          parseApiError(response.status, errorData, "No se pudo asignar el rol").message
        );
      }

      const result = (await response.json().catch(() => null)) as { usuario_pendiente?: boolean; message?: string } | null;

      // Si la persona aún no había iniciado sesión, se avisa que el rol queda
      // listo para cuando entre.
      setNotice(result?.usuario_pendiente ? (result.message ?? null) : null);

      form.reset();
      formDirty.check();
      unsaved.leave(() => router.refresh());

    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Ocurrió un error inesperado"
      );
    } finally {
      submitGuard.finish();
      setSaving(false);
    }
  }

  return (
    <form ref={formRef} onSubmit={handleSubmit} onChange={formDirty.check}>
      <div className="flex flex-wrap items-end gap-4">
        <FormField
          label="Correo del usuario"
          htmlFor="role_email"
          required
          className="min-w-[16rem] flex-1"
        >
          <input
            id="role_email"
            name="email"
            type="email"
            readOnly={saving}
            required
            placeholder="persona@grupogranauto.mx"
            className={inputClass}
          />
        </FormField>

        <FormField label="Rol" htmlFor="role_rol" className="w-44">
          <select
            id="role_rol"
            name="rol"
            defaultValue="ADMIN"
            className={inputClass}
          >
            {ROLES.map((rol) => (
              <option key={rol} value={rol}>
                {rol}
              </option>
            ))}
          </select>
        </FormField>

        <LoadingButton type="submit" loading={saving} loadingLabel="Asignando...">
          <UserPlus className="h-4 w-4" aria-hidden="true" />
          Asignar rol
        </LoadingButton>
      </div>

      <p className="mt-4 text-sm text-muted">
        VIEWER y EDITOR necesitan al menos un catálogo:{" "}
        <Link href="/accesos" className="font-semibold text-primary hover:underline">
          Administrar desde Accesos
        </Link>
        .
      </p>

      {notice && (
        <p
          role="status"
          className="mt-4 rounded-md border border-primary-soft-border bg-primary-soft px-3 py-2 text-sm text-primary"
        >
          {notice}
        </p>
      )}

      {error && (
        <Alert tone="danger" className="mt-4">
          {error}
        </Alert>
      )}

      <UnsavedChangesDialog {...unsaved.dialog} />
    </form>
  );
}
