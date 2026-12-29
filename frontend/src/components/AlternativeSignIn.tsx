"use client";

import { ChevronRight, Eye, EyeOff, Lock, Mail, Smartphone } from "lucide-react";
import { useState, type FormEvent, type ReactNode } from "react";

import Alert from "@/components/ui/Alert";
import FormField, { inputClass } from "@/components/ui/FormField";
import LoadingButton from "@/components/ui/LoadingButton";
import { MSG_VERIFY_EMAIL, sendPasswordLink, signInWithMicrosoft, signInWithPassword, startPhoneSignIn } from "@/lib/accountActions";
import { AUTH_METHODS, authErrorMessage, toE164 } from "@/lib/authMethods";
import { useSubmitGuard } from "@/lib/useGuardedAction";

type Notice = { tone: "success" | "danger"; text: string; from: string } | null;

const fieldIcon = "pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted";

const message = (error: unknown) => (error instanceof Error && !("code" in error) ? error.message : authErrorMessage(error));

// Alternativas a Google: Microsoft, correo o usuario con contrasena y telefono por SMS. Cada una aparece solo si esta encendida; el backend es quien autoriza.
// `children` (separador y boton de Google) va entre el formulario de contrasena y la entrada por SMS, que empieza como un boton y al elegirlo pide el telefono.
export default function AlternativeSignIn({ disabled, onStart, children }: { disabled: boolean; onStart: () => void; children?: ReactNode }) {
  const [identifier, setIdentifier] = useState("");
  const [password, setPassword] = useState("");
  const [phoneOpen, setPhoneOpen] = useState(false);
  const [phone, setPhone] = useState("");
  const [code, setCode] = useState("");
  const [confirm, setConfirm] = useState<((value: string) => Promise<void>) | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [showPassword, setShowPassword] = useState(false);
  const [notice, setNotice] = useState<Notice>(null);
  const submitGuard = useSubmitGuard();
  const blocked = disabled || busy !== null;

  if (!AUTH_METHODS.microsoft && !AUTH_METHODS.password && !AUTH_METHODS.phone) {
    return <>{children}</>;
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
        setNotice({ tone: "success", text: done, from: name });
      }
    } catch (error) {
      setNotice({ tone: "danger", text: message(error), from: name });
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

  const noticeAlert = notice && (
    <Alert tone={notice.tone} role={notice.tone === "success" ? "status" : "alert"}>
      {notice.text}
    </Alert>
  );

  return (
    <>
    <div className="mt-10 space-y-4">
      {AUTH_METHODS.password && (
        <form onSubmit={submitPassword} className="space-y-4">
          <FormField label="Correo o nombre de usuario" htmlFor="login_identifier">
            <div className="relative">
              <Mail className={fieldIcon} strokeWidth={1.75} aria-hidden="true" />
              <input id="login_identifier" autoComplete="username" placeholder="ejemplo@corporativo.com" required maxLength={254} value={identifier} onChange={(event) => setIdentifier(event.target.value)} className={`${inputClass} min-h-11 pl-10`} />
            </div>
          </FormField>

          <div className="relative">
            <FormField label="Contraseña" htmlFor="login_password">
              <div className="relative">
                <Lock className={fieldIcon} strokeWidth={1.75} aria-hidden="true" />
                <input id="login_password" type={showPassword ? "text" : "password"} autoComplete="current-password" placeholder="••••••••" required maxLength={128} value={password} onChange={(event) => setPassword(event.target.value)} className={`${inputClass} min-h-11 px-10`} />
                <button
                  type="button"
                  aria-label={showPassword ? "Ocultar contraseña" : "Mostrar contraseña"}
                  aria-pressed={showPassword}
                  onClick={() => setShowPassword((value) => !value)}
                  className="absolute right-1.5 top-1/2 -translate-y-1/2 rounded-md p-2 text-muted hover:text-ink"
                >
                  {showPassword ? <EyeOff className="h-4 w-4" aria-hidden="true" /> : <Eye className="h-4 w-4" aria-hidden="true" />}
                </button>
              </div>
            </FormField>

            <button
              type="button"
              disabled={blocked}
              className="absolute right-0 top-0 text-[13px] text-muted underline-offset-2 hover:text-primary hover:underline"
              onClick={() => void run("reset", async () => {
                if (!identifier.includes("@")) {
                  throw new Error("Escribe tu correo para enviarte el enlace.");
                }

                await sendPasswordLink(identifier);

                return "Si el correo tiene una cuenta, recibirás un enlace para cambiar la contraseña.";
              })}
            >
              ¿Olvidaste tu contraseña?
            </button>
          </div>

          <LoadingButton type="submit" variant="primary" className="min-h-11 w-full" loading={busy === "password"} loadingLabel="Entrando..." disabled={blocked}>
            Iniciar sesión
            <ChevronRight className="h-4 w-4" aria-hidden="true" />
          </LoadingButton>
        </form>
      )}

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

      <div id="login_recaptcha" />

      {notice && notice.from !== "phone" && noticeAlert}
    </div>

      {children}

      {AUTH_METHODS.phone && !phoneOpen && (
        <button
          type="button"
          disabled={blocked}
          onClick={() => setPhoneOpen(true)}
          className="mt-3 flex min-h-12 w-full items-center justify-center gap-3 rounded-md border border-line-strong bg-surface px-5 text-sm font-semibold text-ink transition-colors duration-100 hover:bg-hover disabled:cursor-not-allowed disabled:opacity-60"
        >
          <Smartphone className="h-5 w-5" aria-hidden="true" />
          Entrar con SMS
        </button>
      )}

      {AUTH_METHODS.phone && phoneOpen && (
        <form onSubmit={submitPhone} className="mt-3 space-y-3">
          <FormField label="Teléfono verificado" htmlFor="login_phone">
            <input
              id="login_phone"
              autoFocus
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
            {confirm ? "Confirmar código" : "Enviar código"}
          </LoadingButton>
        </form>
      )}

      {notice?.from === "phone" && <div className="mt-3">{noticeAlert}</div>}
    </>
  );
}
