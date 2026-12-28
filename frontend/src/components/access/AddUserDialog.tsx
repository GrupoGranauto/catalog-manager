"use client";

import { UserPlus, X } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";

import CatalogPicker from "@/components/access/CatalogPicker";
import Alert from "@/components/ui/Alert";
import UnsavedChangesDialog from "@/components/ui/UnsavedChangesDialog";
import { requestLeave } from "@/lib/unsavedChanges";
import { useUnsavedChanges } from "@/lib/useUnsavedChanges";
import FormField, { inputClass } from "@/components/ui/FormField";
import ButtonGroup from "@/components/ui/ButtonGroup";
import { modalFooterClass } from "@/components/ui/FormActions";
import LoadingButton from "@/components/ui/LoadingButton";
import Modal from "@/components/ui/Modal";
import MultiSelect from "@/components/ui/MultiSelect";
import PhotoField from "@/components/ui/PhotoField";
import { btnSecondary } from "@/components/ui/buttons";
import { ASSIGNABLE_ROLES, needsCatalogs, type AccessOptions } from "@/lib/accessAdmin";
import { EMPTY_SELECTION, clearCatalogs, planGrants, setOrganizationCatalogs, toggleOrganization, type GrantSelection } from "@/lib/grantMultiple";
import { useSubmitGuard } from "@/lib/useGuardedAction";
import { AUTH_METHODS } from "@/lib/authMethods";
import { AccessApiError, createAccessUser, getAccessOptions, getJobTitles, type JobTitles } from "@/services/access";

interface CreatedUser {
  usuario_id: string;
  email: string;
  domain_allowed: boolean;
  // false: el correo ya existia (no se cambiaron sus datos).
  created: boolean;
  // Accesos concedidos en el alta y avisos de lo que no se aplico.
  granted: number;
  warnings: string[];
}

interface AddUserDialogProps {
  open: boolean;
  onClose: () => void;
  onCreated: (user: CreatedUser) => void;
}

const describeError = (error: unknown) => (error instanceof AccessApiError ? error.message : "Ocurrió un error inesperado.");

// Alta integral en una sola pantalla: datos personales, rol, organizaciones y catalogos -> resumen -> confirmar. Todo es obligatorio salvo el telefono y la fotografia (se puede agregar despues). El backend
// valida todo antes de escribir y no duplica correos ni cambia los datos de quien ya existe.
function AddUserForm({ onClose, onCreated, onBusy }: { onClose: () => void; onCreated: (user: CreatedUser) => void; onBusy: (busy: boolean) => void }) {
  const [email, setEmail] = useState("");
  const [nombre, setNombre] = useState("");
  const [username, setUsername] = useState("");
  const [puestoId, setPuestoId] = useState("");
  const [titles, setTitles] = useState<JobTitles["data"]>([]);
  const [password, setPassword] = useState("");
  const [telefono, setTelefono] = useState("");
  const [foto, setFoto] = useState<string | null>(null);
  const [rol, setRol] = useState<string>("VIEWER");
  const [selection, setSelection] = useState<GrantSelection>(EMPTY_SELECTION);
  const [options, setOptions] = useState<AccessOptions | null>(null);
  const [reviewing, setReviewing] = useState(false);
  const [saving, setSaving] = useState(false);
  const submitGuard = useSubmitGuard();
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;

    getAccessOptions().then(
      (result) => active && setOptions(result),
      (err) => active && setError(describeError(err))
    );

    // Sin puestos el alta funciona igual: solo no se puede elegir uno.
    getJobTitles().then(
      (result) => active && setTitles(result.data.filter((title) => title.activo)),
      () => undefined
    );

    return () => {
      active = false;
    };
  }, []);

  const unsaved = useUnsavedChanges({
    dirty: [email, nombre, username, puestoId, password, telefono].some((value) => value.trim() !== "") || foto !== null || rol !== "VIEWER" || selection.organizationIds.length > 0,
    busy: saving,
  });

  const puesto = titles.find((title) => title.puesto_id === puestoId)?.nombre ?? "";

  const organizations = options?.organizations ?? [];
  const scoped = needsCatalogs(rol);
  const chosen = organizations.filter((org) => selection.organizationIds.includes(org.organizacion_id));
  const plan = chosen.length === 0 ? null : planGrants({ scoped, organizations, selection });
  const catalogNames = (organizationId: string, ids: string[]) =>
    (organizations.find((org) => org.organizacion_id === organizationId)?.catalogs ?? []).filter((catalog) => ids.includes(catalog.catalogo_id)).map((catalog) => catalog.nombre);

  // Los datos del alta son obligatorios salvo el telefono y la fotografia (el backend lo vuelve a exigir).
  const missing = [
    [nombre.trim(), "nombre"],
    [username.trim(), "nombre de usuario"],
    [puestoId, "puesto"],
    [chosen.length > 0, "organización"],
    ...(AUTH_METHODS.password ? [[password, "contraseña inicial"]] : []),
  ]
    .filter(([value]) => !value)
    .map(([, label]) => label as string);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();

    if (plan?.problem || missing.length > 0) {
      return;
    }

    if (!reviewing) {
      setError(null);
      setReviewing(true);
      return;
    }

    if (!submitGuard.tryStart()) {
      return;
    }

    setSaving(true);
    onBusy(true);
    setError(null);

    try {
      const result = await createAccessUser(email.trim(), {
        ...(nombre.trim() ? { nombre: nombre.trim() } : {}),
        ...(username.trim() ? { nombre_usuario: username.trim() } : {}),
        ...(puestoId ? { puesto_id: puestoId } : {}),
        ...(password ? { password } : {}),
        ...(telefono.trim() ? { telefono: telefono.trim() } : {}),
        ...(foto ? { foto } : {}),
        ...(plan ? { accesos: plan.entries.map((entry) => ({ organizacion_id: entry.organizacionId, rol, catalogo_ids: entry.catalogoIds })) } : {}),
      });
      const nameOf = (id: string) => organizations.find((org) => org.organizacion_id === id)?.nombre ?? id;
      const warnings = (result.accesos ?? []).filter((access) => !access.ok).map((access) => `No se concedió ${nameOf(access.organizacion_id)}: ${access.message}`);

      warnings.push(...(result.avisos ?? []));

      if (!result.created) {
        warnings.unshift("No se cambiaron sus datos personales.");
      } else if (result.perfil_guardado === false) {
        warnings.unshift("No se pudieron guardar el nombre, puesto y teléfono.");
      }

      onCreated({
        usuario_id: result.usuario_id,
        email: result.email,
        domain_allowed: result.domain_allowed,
        created: result.created,
        granted: (result.accesos ?? []).filter((access) => access.ok).length,
        warnings,
      });
    } catch (err) {
      setError(describeError(err));
    } finally {
      submitGuard.finish();
      setSaving(false);
      onBusy(false);
    }
  }

  return (
    <form onSubmit={handleSubmit}>
      <div className="max-h-[55vh] space-y-4 overflow-y-auto pr-1 [@media(max-height:44rem)]:max-h-none" inert={saving}>
        {/* Los datos siguen montados durante el resumen: «Volver» no los pierde. */}
        <div className={reviewing ? "hidden" : "space-y-4"}>
          <FormField label="Correo" htmlFor="new_user_email" required>
            <input
              id="new_user_email"
              type="email"
              required
              data-autofocus
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              placeholder="persona@grupogranauto.mx"
              className={inputClass}
            />
          </FormField>

          <FormField label="Nombre" htmlFor="new_user_name" required>
            <input id="new_user_name" maxLength={120} value={nombre} onChange={(event) => setNombre(event.target.value)} className={inputClass} />
          </FormField>

          <FormField label="Nombre de usuario" htmlFor="new_user_username" required hint="Único. Letras, números, punto, guion o guion bajo.">
            <input id="new_user_username" maxLength={32} autoComplete="off" value={username} onChange={(event) => setUsername(event.target.value)} className={inputClass} />
          </FormField>

          <FormField label="Puesto" htmlFor="new_user_title" required>
            <select id="new_user_title" value={puestoId} onChange={(event) => setPuestoId(event.target.value)} className={inputClass}>
              <option value="">Seleccionar puesto</option>
              {titles.map((title) => (
                <option key={title.puesto_id} value={title.puesto_id}>
                  {title.nombre}
                </option>
              ))}
            </select>
          </FormField>

          {AUTH_METHODS.password && (
            <FormField label="Contraseña inicial" htmlFor="new_user_password" required hint="Mínimo 8 caracteres con letras y números; la persona deberá cambiarla en su primer acceso.">
              <input id="new_user_password" type="password" autoComplete="new-password" maxLength={128} value={password} onChange={(event) => setPassword(event.target.value)} className={inputClass} />
            </FormField>
          )}

          <FormField label="Teléfono" htmlFor="new_user_phone">
            <input id="new_user_phone" type="tel" maxLength={20} value={telefono} onChange={(event) => setTelefono(event.target.value)} className={inputClass} />
          </FormField>

          <FormField label="Fotografía" htmlFor="new_user_photo">
            <PhotoField id="new_user_photo" value={foto} onChange={setFoto} />
          </FormField>

          <FormField label="Rol" htmlFor="new_user_role">
            <select
              id="new_user_role"
              value={rol}
              onChange={(event) => {
                setRol(event.target.value);
                setSelection((previous) => clearCatalogs(previous));
              }}
              className={inputClass}
            >
              {ASSIGNABLE_ROLES.map((role) => (
                <option key={role} value={role}>
                  {role}
                </option>
              ))}
            </select>
          </FormField>

          <FormField label="Organizaciones" htmlFor="new_user_orgs" required hint="Al menos una.">
            <MultiSelect
              id="new_user_orgs"
              options={organizations.map((org) => ({ value: org.organizacion_id, label: org.nombre }))}
              selected={selection.organizationIds}
              onToggle={(id) => setSelection((previous) => toggleOrganization(previous, id))}
              placeholder={options ? "Seleccionar organizaciones" : "Cargando..."}
              noun="organización"
              nounPlural="organizaciones"
              disabled={!options}
            />
          </FormField>

          {chosen.length > 0 &&
            (scoped ? (
              <FormField label="Catálogos" required hint="Selecciona al menos uno en cada organización. Solo verá y usará los elegidos.">
                <div className="space-y-4">
                  {chosen.map((org) => (
                    <section key={org.organizacion_id} aria-label={`Catálogos de ${org.nombre}`}>
                      <h3 className="mb-2 border-b border-line pb-1 text-sm font-semibold text-ink">{org.nombre}</h3>

                      <CatalogPicker
                        idPrefix={`new-user-cat-${org.organizacion_id}`}
                        catalogs={org.catalogs}
                        selected={selection.catalogsByOrganization[org.organizacion_id] ?? []}
                        onChange={(ids) => setSelection((previous) => setOrganizationCatalogs(previous, org.organizacion_id, ids))}
                      />
                    </section>
                  ))}
                </div>
              </FormField>
            ) : (
              <p className="rounded-md border border-primary-soft-border bg-primary-soft px-3 py-2 text-sm text-primary">Todos los catálogos de cada organización seleccionada</p>
            ))}

          {plan?.problem && <p className="text-xs text-muted">{plan.problem}</p>}
          {email.trim() && missing.length > 0 && <p className="text-xs text-muted">Falta: {missing.join(", ")}.</p>}
        </div>

        {reviewing && (
          <dl className="space-y-2 text-sm" aria-label="Resumen del alta">
            {[
              ["Correo", email.trim()],
              ["Nombre", nombre.trim()],
              ["Usuario", username.trim()],
              ["Puesto", puesto],
              ["Teléfono", telefono.trim() || "Sin registrar"],
              ["Fotografía", foto ? "Incluida" : "Sin registrar"],
              ...(AUTH_METHODS.password ? [["Contraseña", "Inicial asignada"]] : []),
            ].map(([label, value]) => (
              <div key={label} className="flex gap-2">
                <dt className="w-24 shrink-0 text-muted">{label}</dt>
                <dd className="min-w-0 break-words text-ink">{value}</dd>
              </div>
            ))}

            <div className="flex gap-2">
              <dt className="w-24 shrink-0 text-muted">Acceso</dt>
              <dd className="min-w-0 text-ink">
                {plan ? (
                  <ul className="space-y-1">
                    {plan.entries.map((entry) => (
                      <li key={entry.organizacionId}>
                        <span className="font-medium">{entry.nombre}</span> — {rol}
                        {scoped ? `: ${catalogNames(entry.organizacionId, entry.catalogoIds).join(", ")}` : " (todos los catálogos)"}
                      </li>
                    ))}
                    {plan.skipped.map((org) => (
                      <li key={org.organizacionId} className="text-muted">
                        {org.nombre}: sin catálogos activos, no se concede
                      </li>
                    ))}
                  </ul>
                ) : (
                  "Sin acceso. No tendrá acceso hasta que le concedas una organización, un rol y, si es VIEWER o EDITOR, al menos un catálogo."
                )}
              </dd>
            </div>
          </dl>
        )}

        {error && <Alert tone="danger">{error}</Alert>}
      </div>

      <div className={modalFooterClass}>
        <ButtonGroup>
          <button type="button" onClick={reviewing ? () => setReviewing(false) : () => unsaved.request(onClose)} disabled={saving} className={btnSecondary}>
            <X className="h-4 w-4" aria-hidden="true" />
            {reviewing ? "Volver" : "Cancelar"}
          </button>

          <LoadingButton type="submit" icon={<UserPlus className="h-4 w-4" aria-hidden="true" />} loading={saving} loadingLabel="Agregando..." disabled={!email.trim() || missing.length > 0 || Boolean(plan?.problem)}>
            {reviewing ? "Confirmar alta" : "Revisar alta"}
          </LoadingButton>
        </ButtonGroup>
      </div>

      <UnsavedChangesDialog {...unsaved.dialog} />
    </form>
  );
}

// Cierre por la X, el fondo o Escape: lo decide el formulario abierto (pregunta si hay datos capturados).
export default function AddUserDialog({ open, onClose, onCreated }: AddUserDialogProps) {
  const [busy, setBusy] = useState(false);

  return (
    <Modal
      open={open}
      size="lg"
      title="Agregar usuario"
      description="Registra a una persona que aún no ha entrado, con sus datos y accesos."
      // No se cierra mientras hay una peticion en curso.
      busy={busy}
      onClose={() => requestLeave(onClose)}
    >
      <AddUserForm onClose={onClose} onCreated={onCreated} onBusy={setBusy} />
    </Modal>
  );
}
