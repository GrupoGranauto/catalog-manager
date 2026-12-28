"use client";

import { useEffect, useState, type FormEvent } from "react";

import Alert from "@/components/ui/Alert";
import Card from "@/components/ui/Card";
import FormField, { inputClass } from "@/components/ui/FormField";
import LoadingButton from "@/components/ui/LoadingButton";
import PhotoField from "@/components/ui/PhotoField";
import UnsavedChangesDialog from "@/components/ui/UnsavedChangesDialog";
import type { AccessUser } from "@/lib/accessAdmin";
import { AUTH_METHODS } from "@/lib/authMethods";
import { useSubmitGuard } from "@/lib/useGuardedAction";
import { useUnsavedChanges } from "@/lib/useUnsavedChanges";
import { AccessApiError, getJobTitles, updateAccessUser, type JobTitles } from "@/services/access";

// Datos globales de la persona. Nombre, usuario, telefono, puesto y fotografia los edita quien administra alguna de sus organizaciones; correo y contrasena, solo un SUPER_ADMIN.
export default function UserDataCard({ user, photo, onChanged }: { user: AccessUser; photo: string | null; onChanged: () => void }) {
  const [nombre, setNombre] = useState(user.nombre);
  const [foto, setFoto] = useState<string | null>(null);
  const [username, setUsername] = useState(user.nombre_usuario ?? "");
  const [puestoId, setPuestoId] = useState(user.puesto_id ?? "");
  const [telefono, setTelefono] = useState(user.telefono ?? "");
  const [email, setEmail] = useState(user.email);
  const [password, setPassword] = useState("");
  const [titles, setTitles] = useState<JobTitles["data"]>([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submitGuard = useSubmitGuard();
  const editable = user.datos_editables !== false;
  const total = user.organizaciones_total ?? 0;
  // Lo ultimo que confirmo el servidor (la ficha puede tardar en recargarse, y la fotografia no la vuelve a montar).
  const [saved, setSaved] = useState<string | null>(null);
  const emailEditable = editable && user.correo_editable === true;
  const passwordEditable = editable && user.password_editable === true && AUTH_METHODS.password;
  const phoneChanged = telefono.trim() !== (user.telefono ?? "");
  const emailChanged = emailEditable && email.trim() !== "" && email.trim().toLowerCase() !== user.email.toLowerCase();
  const current = JSON.stringify([nombre.trim(), username.trim(), puestoId, foto, telefono.trim(), email.trim(), password]);
  const changed =
    current !== saved &&
    (nombre.trim() !== user.nombre || username.trim() !== (user.nombre_usuario ?? "") || puestoId !== (user.puesto_id ?? "") || foto !== null || phoneChanged || emailChanged || password !== "");
  const unsaved = useUnsavedChanges({ dirty: editable && changed, busy: saving });

  useEffect(() => {
    let active = true;

    getJobTitles().then(
      (result) => active && setTitles(result.data),
      () => undefined
    );

    return () => {
      active = false;
    };
  }, []);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();

    if (!changed || !submitGuard.tryStart()) {
      return;
    }

    setSaving(true);
    setError(null);

    try {
      await updateAccessUser(user.usuario_id, {
        ...(nombre.trim() && nombre.trim() !== user.nombre ? { nombre: nombre.trim() } : {}),
        ...(foto ? { foto } : {}),
        ...(username.trim() && username.trim() !== (user.nombre_usuario ?? "") ? { nombre_usuario: username.trim() } : {}),
        ...(puestoId && puestoId !== (user.puesto_id ?? "") ? { puesto_id: puestoId } : {}),
        ...(phoneChanged ? { telefono: telefono.trim() } : {}),
        ...(emailChanged ? { email: email.trim() } : {}),
        ...(passwordEditable && password ? { password } : {}),
      });
      setPassword("");
      setSaved(JSON.stringify([nombre.trim(), username.trim(), puestoId, foto, telefono.trim(), email.trim(), ""]));
      onChanged();
    } catch (err) {
      setError(err instanceof AccessApiError ? err.message : "Ocurrió un error inesperado.");
    } finally {
      submitGuard.finish();
      setSaving(false);
    }
  }

  return (
    <Card>
      <form onSubmit={handleSubmit} className="space-y-3">
        <div className="grid gap-3 sm:grid-cols-2">
          <FormField label="Nombre" htmlFor="user_name">
            <input id="user_name" maxLength={120} autoComplete="off" disabled={!editable || saving} value={nombre} onChange={(event) => setNombre(event.target.value)} className={inputClass} />
          </FormField>

          <FormField label="Nombre de usuario" htmlFor="user_username">
            <input id="user_username" maxLength={32} autoComplete="off" disabled={!editable || saving} value={username} onChange={(event) => setUsername(event.target.value)} className={inputClass} />
          </FormField>

          <FormField label="Correo" htmlFor="user_email">
            <input id="user_email" type="email" maxLength={254} autoComplete="off" disabled={!emailEditable || saving} value={email} onChange={(event) => setEmail(event.target.value)} className={inputClass} />
          </FormField>

          <FormField label="Teléfono" htmlFor="user_phone">
            <input id="user_phone" type="tel" maxLength={20} autoComplete="off" disabled={!editable || saving} value={telefono} onChange={(event) => setTelefono(event.target.value)} className={inputClass} />
          </FormField>

          {passwordEditable && (
            <FormField label="Contraseña nueva" htmlFor="user_password" hint="Opcional. Mínimo 8 caracteres con letras y números; la persona deberá cambiarla al entrar.">
              <input id="user_password" type="password" autoComplete="new-password" maxLength={128} disabled={saving} value={password} onChange={(event) => setPassword(event.target.value)} className={inputClass} />
            </FormField>
          )}

          <FormField label="Puesto" htmlFor="user_title">
            <select id="user_title" disabled={!editable || saving} value={puestoId} onChange={(event) => setPuestoId(event.target.value)} className={inputClass}>
              <option value="" disabled={Boolean(user.puesto_id)}>
                Sin puesto
              </option>
              {titles
                .filter((title) => title.activo || title.puesto_id === puestoId)
                .map((title) => (
                  <option key={title.puesto_id} value={title.puesto_id}>
                    {title.nombre}
                  </option>
                ))}
            </select>
          </FormField>
        </div>

        {editable && <PhotoField id="user_photo" value={foto ?? photo} onChange={setFoto} removable={foto !== null} disabled={saving} />}

        {editable && total > 1 && <Alert tone="warning">Pertenece a {total} organizaciones: los cambios aplican en todas.</Alert>}
        {!editable && <p className="text-xs text-muted">No tienes permiso para modificar los datos de esta persona.</p>}
        {error && <Alert tone="danger">{error}</Alert>}

        {editable && (
          <div className="flex justify-end">
            <LoadingButton type="submit" variant="secondary" loading={saving} loadingLabel="Guardando..." disabled={!changed}>
              Guardar datos
            </LoadingButton>
          </div>
        )}

        <UnsavedChangesDialog {...unsaved.dialog} />
      </form>
    </Card>
  );
}
