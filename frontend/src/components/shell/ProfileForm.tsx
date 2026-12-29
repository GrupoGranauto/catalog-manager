"use client";

import { useState, type FormEvent } from "react";

import Alert from "@/components/ui/Alert";
import FormActions from "@/components/ui/FormActions";
import FormField, { inputClass } from "@/components/ui/FormField";
import LoadingButton from "@/components/ui/LoadingButton";
import UnsavedChangesDialog from "@/components/ui/UnsavedChangesDialog";
import { useUnsavedChanges } from "@/lib/useUnsavedChanges";
import PhotoField from "@/components/ui/PhotoField";
import { btnSecondary, btnSmall } from "@/components/ui/buttons";
import { useAuth } from "@/context/AuthContext";
import { changeEmail, changePassword, linkProvider, sendPasswordLink, startPhoneVerification } from "@/lib/accountActions";
import { AUTH_METHODS, authErrorMessage, toE164 } from "@/lib/authMethods";
import type { MyProfile } from "@/lib/profile";
import { useSubmitGuard } from "@/lib/useGuardedAction";
import { saveMyProfile } from "@/lib/useMyProfile";
import { removeMyPhoto, restoreMyPhoto, saveMyPhoto, updateMyProfile } from "@/services/me";

type Notice = { tone: "success" | "danger"; text: string } | null;

const message = (error: unknown) => (error instanceof Error && !("code" in error) ? error.message : authErrorMessage(error));

function ReadOnly({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex gap-2">
      <dt className="shrink-0 text-muted">{label}:</dt>
      <dd className="min-w-0 break-words text-ink">{value}</dd>
    </div>
  );
}

// Mi perfil (sección de Configuración), con la seguridad de la cuenta debajo. La persona edita nombre, fotografía, correo, teléfono, contraseña y métodos de acceso; nombre de usuario,
// puesto y organizaciones son de solo lectura y el rol no se muestra. Correo y teléfono solo cambian ya verificados.
export default function ProfileForm({ profile, userId, onClose, onBusy }: { profile: MyProfile; userId: string; onClose: () => void; onBusy: (busy: boolean) => void }) {
  const { user } = useAuth();
  const [nombre, setNombre] = useState(profile.nombre);
  const [telefono, setTelefono] = useState(profile.telefono ?? "");
  // `undefined` = sin cambios en la fotografia.
  const [foto, setFoto] = useState<string | null | undefined>(undefined);
  const [email, setEmail] = useState("");
  // Correo cuyo enlace de verificacion ya se envio: deja de contar como un cambio sin guardar.
  const [sentEmail, setSentEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [confirmPhone, setConfirmPhone] = useState<((value: string) => Promise<void>) | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<Notice>(null);
  const submitGuard = useSubmitGuard();
  const disabled = busy !== null || !profile.available;
  const phoneChanged = telefono.trim() !== (profile.telefono ?? "");
  // Un telefono nuevo necesita verificacion por SMS; borrarlo no.
  const needsCode = phoneChanged && telefono.trim() !== "";
  const unsaved = useUnsavedChanges({
    dirty: nombre.trim() !== profile.nombre || phoneChanged || foto !== undefined || email.trim() !== sentEmail || password !== "" || code.trim() !== "",
    busy: busy !== null,
  });
  const providers = new Set(user?.providerData.map((provider) => provider.providerId));
  const signedWithPhone = providers.has("phone") && AUTH_METHODS.phone;

  async function run(name: string, action: () => Promise<string | void>) {
    if (!submitGuard.tryStart()) {
      return;
    }

    setBusy(name);
    onBusy(true);
    setNotice(null);

    try {
      const done = await action();

      if (done) {
        setNotice({ tone: "success", text: done });
      }
    } catch (error) {
      setNotice({ tone: "danger", text: message(error) });
    } finally {
      submitGuard.finish();
      setBusy(null);
      onBusy(false);
    }
  }

  function handleSubmit(event: FormEvent) {
    event.preventDefault();

    void run("save", async () => {
      if (foto !== undefined && (foto !== null || profile.foto_version)) {
        saveMyProfile(userId, await (foto ? saveMyPhoto(foto) : removeMyPhoto()));
        setFoto(undefined);
      }

      // Borrar el teléfono no necesita verificación; uno nuevo solo se guarda al verificarlo.
      const removePhone = phoneChanged && !needsCode;
      saveMyProfile(userId, await updateMyProfile(removePhone ? { nombre: nombre.trim(), telefono: "" } : { nombre: nombre.trim() }));

      // Lo que sigue pendiente de verificar o confirmar no se descarta en silencio: la ventana queda abierta y lo dice.
      const pending = [needsCode && "el teléfono", email.trim() !== sentEmail && "el correo", password !== "" && "la contraseña"].filter(Boolean);

      if (pending.length) {
        return `Guardamos tu perfil. Falta verificar o confirmar ${pending.join(" y ")} con su botón.`;
      }

      onClose();
    });
  }

  function sendCode() {
    void run("phone", async () => {
      const phone = toE164(telefono);

      if (!user || !phone) {
        throw new Error("Escribe el teléfono con 10 dígitos o con lada internacional (+).");
      }

      const confirm = await startPhoneVerification(user, phone, "profile_recaptcha");
      setConfirmPhone(() => confirm);

      return "Te enviamos un código por SMS.";
    });
  }

  function verifyCode() {
    void run("code", async () => {
      await confirmPhone?.(code.trim());
      const saved = await updateMyProfile({ telefono: toE164(telefono) ?? telefono.trim() });
      saveMyProfile(userId, saved);
      // El campo queda igual a lo guardado: ya no hay nada pendiente de verificar.
      setTelefono(saved.telefono ?? "");
      setConfirmPhone(null);
      setCode("");

      return "Teléfono verificado y guardado.";
    });
  }

  return (
    <form onSubmit={handleSubmit} className="flex flex-1 flex-col gap-4">
      {!profile.available && <Alert tone="danger">El perfil todavía no está disponible.</Alert>}

      <div className="flex flex-col-reverse gap-4 sm:flex-row sm:items-start">
        <div className="min-w-0 flex-1 space-y-4">
          <dl className="space-y-1 text-sm">
            <ReadOnly label="Usuario" value={profile.nombre_usuario || "Sin asignar"} />
            <ReadOnly label="Puesto" value={profile.puesto || "Sin registrar"} />
            <ReadOnly label="Organizaciones" value={profile.organizaciones.join(", ") || "Sin organizaciones"} />
          </dl>

          <div className="max-w-md">
            <FormField label="Nombre" htmlFor="profile_name" required>
              <input id="profile_name" required maxLength={120} autoComplete="name" value={nombre} disabled={disabled} onChange={(event) => setNombre(event.target.value)} className={inputClass} />
            </FormField>
          </div>

          {/* Mismo tope de ancho para los campos; los datos de solo lectura usan todo el espacio. */}
          <div className="max-w-md space-y-4 pt-2">
            <h4 className="text-base font-semibold text-ink">Seguridad</h4>

            <FormField label="Correo" htmlFor="profile_email" hint={profile.opciones.cambio_correo ? `Actual: ${profile.email}. Cambia al abrir el enlace que llega al correo nuevo.` : undefined}>
              <div className="flex flex-wrap gap-2">
                <input
                  id="profile_email"
                  type="email"
                  maxLength={254}
                  autoComplete="email"
                  value={profile.opciones.cambio_correo ? email : profile.email}
                  placeholder={profile.opciones.cambio_correo ? "Correo nuevo" : undefined}
                  readOnly={!profile.opciones.cambio_correo}
                  disabled={disabled}
                  onChange={(event) => setEmail(event.target.value)}
                  className={`${inputClass} min-w-0 flex-1`}
                />
                {profile.opciones.cambio_correo && (
                  <LoadingButton
                    variant="secondary"
                    className={btnSmall}
                    loading={busy === "email"}
                    loadingLabel="Enviando..."
                    disabled={disabled || !email.includes("@")}
                    onClick={() => void run("email", async () => {
                      if (!user) return;
                      await changeEmail(user, email);
                      setSentEmail(email.trim());

                      return "Revisa el correo nuevo y abre el enlace para confirmar el cambio.";
                    })}
                  >
                    Verificar correo
                  </LoadingButton>
                )}
              </div>
            </FormField>

            <FormField label="Teléfono" htmlFor="profile_phone" hint={profile.opciones.cambio_telefono ? undefined : "La verificación por SMS aún no está habilitada."}>
              <div className="flex flex-wrap gap-2">
                <input
                  id="profile_phone"
                  type="tel"
                  maxLength={20}
                  autoComplete="tel"
                  value={telefono}
                  readOnly={!profile.opciones.cambio_telefono && !profile.telefono}
                  disabled={disabled}
                  onChange={(event) => {
                    setTelefono(event.target.value);
                    setConfirmPhone(null);
                  }}
                  className={`${inputClass} min-w-0 flex-1`}
                />
                {profile.opciones.cambio_telefono && needsCode && (
                  <LoadingButton variant="secondary" className={btnSmall} loading={busy === "phone"} loadingLabel="Enviando..." disabled={disabled} onClick={sendCode}>
                    Verificar por SMS
                  </LoadingButton>
                )}
              </div>
            </FormField>

            {confirmPhone && (
              <FormField label="Código SMS" htmlFor="profile_code">
                <div className="flex gap-2">
                  <input id="profile_code" inputMode="numeric" autoComplete="one-time-code" maxLength={8} disabled={disabled} value={code} onChange={(event) => setCode(event.target.value)} className={`${inputClass} min-w-0 flex-1`} />
                  <LoadingButton variant="secondary" className={btnSmall} loading={busy === "code"} loadingLabel="Verificando..." disabled={disabled || code.trim().length < 6} onClick={verifyCode}>
                    Confirmar código
                  </LoadingButton>
                </div>
              </FormField>
            )}

            {profile.opciones.cambio_contrasena && (
              <FormField label="Contraseña" htmlFor="profile_password" hint="Se cambia con un enlace a tu correo.">
                <div className="flex flex-wrap gap-2">
                  {signedWithPhone && (
                    <input id="profile_password" type="password" autoComplete="new-password" maxLength={128} disabled={disabled} value={password} placeholder="Contraseña nueva" onChange={(event) => setPassword(event.target.value)} className={`${inputClass} min-w-0 flex-1`} />
                  )}
                  {signedWithPhone && (
                    <LoadingButton
                      variant="secondary"
                      className={btnSmall}
                      loading={busy === "password"}
                      loadingLabel="Guardando..."
                      disabled={disabled || password.length < 8}
                      onClick={() => void run("password", async () => {
                        if (!user) return;
                        await changePassword(user, password);
                        setPassword("");

                        return "Contraseña actualizada.";
                      })}
                    >
                      Cambiar contraseña
                    </LoadingButton>
                  )}
                  <LoadingButton
                    variant="secondary"
                    className={btnSmall}
                    loading={busy === "link"}
                    loadingLabel="Enviando..."
                    disabled={disabled}
                    onClick={() => void run("link", async () => {
                      await sendPasswordLink(profile.email);

                      return "Enviamos el enlace a tu correo.";
                    })}
                  >
                    Enviar enlace
                  </LoadingButton>
                </div>
              </FormField>
            )}

            {AUTH_METHODS.microsoft && user && !providers.has("microsoft.com") && (
              <LoadingButton
                variant="secondary"
                className={btnSmall}
                loading={busy === "microsoft"}
                loadingLabel="Vinculando..."
                disabled={disabled}
                onClick={() => void run("microsoft", async () => {
                  await linkProvider(user, "microsoft.com");

                  return "Cuenta de Microsoft vinculada.";
                })}
              >
                Vincular Microsoft
              </LoadingButton>
            )}

            <div id="profile_recaptcha" />
          </div>
        </div>

        <div className="mx-auto w-full max-w-48 shrink-0 space-y-2 sm:w-44">
          <PhotoField id="profile_photo" stacked value={foto === undefined ? (profile.foto ?? null) : foto} onChange={setFoto} disabled={disabled} />

          {profile.foto_restaurable_hasta && (
            <LoadingButton
              variant="secondary"
              className={btnSmall}
              loading={busy === "restore"}
              loadingLabel="Restaurando..."
              disabled={disabled}
              onClick={() => void run("restore", async () => {
                saveMyProfile(userId, await restoreMyPhoto());
                setFoto(undefined);

                return "Fotografía anterior restaurada.";
              })}
            >
              Restaurar anterior
            </LoadingButton>
          )}
        </div>
      </div>

      {notice && (
        <Alert tone={notice.tone} role={notice.tone === "success" ? "status" : "alert"}>
          {notice.text}
        </Alert>
      )}

      <FormActions dock="panel">
        <button type="button" onClick={() => unsaved.request(onClose)} disabled={busy !== null} className={btnSecondary}>
          Cancelar
        </button>

        <LoadingButton type="submit" loading={busy === "save"} loadingLabel="Guardando..." disabled={disabled || !nombre.trim()}>
          Guardar perfil
        </LoadingButton>
      </FormActions>

      <UnsavedChangesDialog {...unsaved.dialog} />
    </form>
  );
}

