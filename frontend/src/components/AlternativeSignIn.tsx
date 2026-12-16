"use client";

import { useState, type FormEvent } from "react";

import Alert from "@/components/ui/Alert";
import FormField, { inputClass } from "@/components/ui/FormField";
import LoadingButton from "@/components/ui/LoadingButton";
import { MSG_VERIFY_EMAIL, sendPasswordLink, signInWithMicrosoft, signInWithPassword, startPhoneSignIn } from "@/lib/accountActions";
import { AUTH_METHODS, authErrorMessage, toE164 } from "@/lib/authMethods";
import { useSubmitGuard } from "@/lib/useGuardedAction";

type Notice = { tone: "success" | "danger"; text: string } | null;

const message = (error: unknown) => (error instanceof Error && !("code" in error) ? error.message : authErrorMessage(error));

// Alternativas a Google: Microsoft, correo o usuario con contrasena y telefono por SMS. Cada una aparece solo si esta encendida; el backend es quien autoriza.
export default function AlternativeSignIn({ disabled, onStart }: { disabled: boolean; onStart: () => void }) {
  const [identifier, setIdentifier] = useState("");
  const [password, setPassword] = useState("");
  const [phone, setPhone] = useState("");
  const [code, setCode] = useState("");
  const [confirm, setConfirm] = useState<((value: string) => Promise<void>) | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<Notice>(null);
  const submitGuard = useSubmitGuard();
  const blocked = disabled || busy !== null;

  if (!AUTH_METHODS.microsoft && !AUTH_METHODS.password && !AUTH_METHODS.phone) {
    return null;
  }

  async function run(name: string, action: () => Promise<string | void>) {
    if (!submitGuard.tryStart()) {
      return;
    }

    setBusy(name);
    setNotice(null);
    onStart();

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
    }
  }

  function submitPassword(event: FormEvent) {
    event.preventDefault();

    void run("password", async () => {
      if ((await signInWithPassword(identifier, password)) === "verify-email") {
        setPassword("");

        return MSG_VERIFY_EMAIL;
      }
    });
  }

  function submitPhone(event: FormEvent) {
    event.preventDefault();

    void run("phone", async () => {
      if (confirm) {
        await confirm(code.trim());
        return;
      }

      const number = toE164(phone);

      if (!number) {
        throw new Error("Escribe el teléfono con 10 dígitos o con lada internacional (+).");
      }

      const next = await startPhoneSignIn(number, "login_recaptcha");
      setConfirm(() => next);

      return "Te enviamos un código por SMS.";
    });
  }

  return (
    <div className="mt-6 space-y-4 border-t border-line pt-6">
      {AUTH_METHODS.microsoft && (
        <LoadingButton
          variant="secondary"
          className="w-full"
          loading={busy === "microsoft"}
          loadingLabel="Entrando..."
          disabled={blocked}
          onClick={() => void run("microsoft", async () => void (await signInWithMicrosoft()))}
        >
          Iniciar sesión con Microsoft
        </LoadingButton>
      )}

      {AUTH_METHODS.password && (
        <form onSubmit={submitPassword} className="space-y-3">
          <FormField label="Correo o nombre de usuario" htmlFor="login_identifier">
            <input id="login_identifier" autoComplete="username" required maxLength={254} value={identifier} onChange={(event) => setIdentifier(event.target.value)} className={inputClass} />
          </FormField>

          <FormField label="Contraseña" htmlFor="login_password">
            <input id="login_password" type="password" autoComplete="current-password" required maxLength={128} value={password} onChange={(event) => setPassword(event.target.value)} className={inputClass} />
          </FormField>

          <LoadingButton type="submit" variant="secondary" className="w-full" loading={busy === "password"} loadingLabel="Entrando..." disabled={blocked || !identifier.trim() || !password}>
            Iniciar sesión
          </LoadingButton>

          <button
            type="button"
            disabled={blocked}
            className="text-sm font-medium text-primary underline-offset-2 hover:underline"
            onClick={() => void run("reset", async () => {
              if (!identifier.includes("@")) {
                throw new Error("Escribe tu correo para enviarte el enlace.");
              }

              await sendPasswordLink(identifier);

              return "Si el correo tiene una cuenta, recibirás un enlace para cambiar la contraseña.";
            })}
          >
            Olvidé mi contraseña
          </button>
        </form>
      )}

      {AUTH_METHODS.phone && (
        <form onSubmit={submitPhone} className="space-y-3">
          <FormField label="Teléfono verificado" htmlFor="login_phone">
            <input
              id="login_phone"
              type="tel"
              autoComplete="tel"
              maxLength={20}
              value={phone}
              onChange={(event) => {
                setPhone(event.target.value);
                setConfirm(null);
              }}
              className={inputClass}
            />
          </FormField>

          {confirm && (
            <FormField label="Código SMS" htmlFor="login_code">
              <input id="login_code" inputMode="numeric" autoComplete="one-time-code" maxLength={8} value={code} onChange={(event) => setCode(event.target.value)} className={inputClass} />
            </FormField>
          )}

          <LoadingButton type="submit" variant="secondary" className="w-full" loading={busy === "phone"} loadingLabel="Un momento..." disabled={blocked || !phone.trim() || (confirm !== null && code.trim().length < 6)}>
            {confirm ? "Confirmar código" : "Entrar con SMS"}
          </LoadingButton>
        </form>
      )}

      <div id="login_recaptcha" />

      {notice && (
        <Alert tone={notice.tone} role={notice.tone === "success" ? "status" : "alert"}>
          {notice.text}
        </Alert>
      )}
    </div>
  );
}
