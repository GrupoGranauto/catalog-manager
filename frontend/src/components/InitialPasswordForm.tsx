"use client";

import { signOut, type User } from "firebase/auth";
import { useState, type FormEvent } from "react";

import Alert from "@/components/ui/Alert";
import FormField, { inputClass } from "@/components/ui/FormField";
import LoadingButton from "@/components/ui/LoadingButton";
import { replaceInitialPassword } from "@/lib/accountActions";
import { authErrorMessage } from "@/lib/authMethods";
import { auth } from "@/lib/firebase";
import { signOutSafely } from "@/lib/signOut";
import { useSubmitGuard } from "@/lib/useGuardedAction";

// Primer acceso con contraseña inicial: no se entra a la aplicación hasta elegir una propia (lo exige el backend).
export default function InitialPasswordForm({ user, onChanged }: { user: User; onChanged: () => void }) {
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submitGuard = useSubmitGuard();
  const valid = password.length >= 8 && /\p{L}/u.test(password) && /\d/.test(password);

  async function submit(event: FormEvent) {
    event.preventDefault();

    if (password !== repeat) {
      setError("Las contraseñas no coinciden.");
      return;
    }

    if (!submitGuard.tryStart()) {
      return;
    }

    setBusy(true);
    setError(null);

    try {
      await replaceInitialPassword(user, password);
      onChanged();
    } catch (cause) {
      setError(cause instanceof Error && !("code" in cause) ? cause.message : authErrorMessage(cause));
    } finally {
      submitGuard.finish();
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="mt-6 space-y-3">
      <p className="text-sm text-muted">Cambia tu contraseña inicial para continuar.</p>

      <FormField label="Contraseña nueva" htmlFor="initial_new_password" hint="Mínimo 8 caracteres con letras y números.">
        <input id="initial_new_password" type="password" autoComplete="new-password" required maxLength={128} value={password} onChange={(event) => setPassword(event.target.value)} className={inputClass} />
      </FormField>

      <FormField label="Repetir contraseña" htmlFor="initial_repeat_password">
        <input id="initial_repeat_password" type="password" autoComplete="new-password" required maxLength={128} value={repeat} onChange={(event) => setRepeat(event.target.value)} className={inputClass} />
      </FormField>

      <LoadingButton type="submit" variant="secondary" className="w-full" loading={busy} loadingLabel="Guardando..." disabled={busy || !valid || !repeat}>
        Cambiar contraseña
      </LoadingButton>

      <button type="button" disabled={busy} className="text-sm font-medium text-primary underline-offset-2 hover:underline" onClick={() => void signOutSafely(() => signOut(auth))}>
        Cerrar sesión
      </button>

      {error && <Alert tone="danger">{error}</Alert>}
    </form>
  );
}
