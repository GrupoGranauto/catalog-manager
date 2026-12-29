"use client";

import { signInWithPopup, signOut } from "firebase/auth";
import { signOutSafely } from "@/lib/signOut";
import {
  ArrowLeftRight,
  Building2,
  KeyRound,
  RefreshCw,
  SlidersHorizontal,
} from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useState, useSyncExternalStore } from "react";

import AlternativeSignIn from "@/components/AlternativeSignIn";
import InitialPasswordForm from "@/components/InitialPasswordForm";
import ThemedWordmark from "@/components/ui/ThemedWordmark";
import Wordmark from "@/components/ui/Wordmark";
import { useAuth } from "@/context/AuthContext";
import { ACCESS_DENIED_MESSAGE, shouldLeaveLogin } from "@/lib/accessGate";
import { AUTH_METHODS } from "@/lib/authMethods";
import { auth, googleProvider } from "@/lib/firebase";
import Alert from "@/components/ui/Alert";

const HIGHLIGHTS = [
  { icon: Building2, label: "Organiza" },
  { icon: SlidersHorizontal, label: "Administra" },
  { icon: ArrowLeftRight, label: "Importa y exporta" },
  { icon: KeyRound, label: "Controla accesos" },
  { icon: RefreshCw, label: "Mantén tu información actualizada" },
];

function GoogleMark() {
  return (
    <svg viewBox="0 0 48 48" className="h-5 w-5" aria-hidden="true">
      <path
        fill="#EA4335"
        d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z"
      />
      <path
        fill="#4285F4"
        d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z"
      />
      <path
        fill="#FBBC05"
        d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z"
      />
      <path
        fill="#34A853"
        d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z"
      />
    </svg>
  );
}

// ?acceso=denegado: una página del servidor recibió el 403 de acceso a la plataforma y envió aquí al usuario.
function subscribeNothing() {
  return () => {};
}

function readDeniedFromUrl() {
  return new URLSearchParams(window.location.search).get("acceso") === "denegado";
}

export default function LoginPage() {
  const router = useRouter();
  const { user, initialized, bootstrap, accessDenied, clearAccessDenied, retry } = useAuth();

  const deniedByServer = useSyncExternalStore(subscribeNothing, readDeniedFromUrl, () => false);

  const [signingIn, setSigningIn] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [usedOtherMethod, setUsedOtherMethod] = useState(false);

  const state = { initialized, hasFirebaseUser: user !== null, bootstrap };

  // Solo se sale de /login estando AUTORIZADO en Catalog Manager. Estar autenticado por Firebase no basta: un usuario
  // rechazado permanece aquí con el mensaje (si saliera a "/", el 403 lo devolvería a /login: bucle).
  useEffect(() => {
    if (shouldLeaveLogin({ initialized, hasFirebaseUser: user !== null, bootstrap }, deniedByServer)) {
      router.replace("/");
    }
  }, [initialized, user, bootstrap, deniedByServer, router]);

  // El servidor ya rechazó esta cuenta: se cierra también la sesión local de Firebase para no dejarla a medias.
  useEffect(() => {
    if (deniedByServer && user) {
      void signOutSafely(() => signOut(auth));
    }
  }, [deniedByServer, user]);

  if (shouldLeaveLogin(state, deniedByServer)) {
    return null;
  }

  const checking = user !== null && bootstrap === "checking";
  const denied = accessDenied || deniedByServer;
  const withAlternatives = AUTH_METHODS.microsoft || AUTH_METHODS.password || AUTH_METHODS.phone;

  // Con otro metodo en curso el boton de Google solo se bloquea; no anuncia que esta entrando.
  const enteringWithGoogle = signingIn || (checking && !usedOtherMethod);

  async function handleLogin() {
    setUsedOtherMethod(false);
    setError(null);
    clearAccessDenied();
    setSigningIn(true);

    try {
      // La salida de /login la decide la autorización (effect de arriba), no el éxito del popup de Google.
      await signInWithPopup(auth, googleProvider);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Error al iniciar sesión"
      );
    } finally {
      setSigningIn(false);
    }
  }

  return (
    <main className="flex min-h-screen flex-col lg:flex-row">
      <section className="relative flex flex-col justify-between overflow-hidden bg-brand-gradient px-8 py-10 text-white sm:px-12 lg:w-[42%] lg:py-14">
        {/* Formas decorativas inclinadas; no son un logotipo. */}
        <div aria-hidden="true" className="pointer-events-none absolute inset-0">
          <div className="absolute -bottom-10 right-8 h-56 w-24 -skew-x-12 rounded-3xl bg-primary/70" />
          <div className="absolute -bottom-16 right-28 h-72 w-24 -skew-x-12 rounded-3xl bg-primary-hover/80" />
          <div className="absolute -bottom-2 right-2 h-12 w-10 -skew-x-12 rounded-xl bg-accent/90 sm:bottom-6 sm:right-0 sm:h-20 sm:w-14 sm:rounded-2xl" />
        </div>

        <div className="relative">
          <Wordmark tone="light" className="w-64 sm:w-80" />

          <p className="mt-8 text-3xl font-extrabold uppercase tracking-wide text-white">
            Catalog Manager
          </p>

          <p className="mt-2 max-w-xs text-lg font-medium leading-snug text-white/90">
            Gestión centralizada de catálogos
          </p>
        </div>

        <ul className="relative mt-10 hidden space-y-4 lg:block">
          {HIGHLIGHTS.map(({ icon: Icon, label }) => (
            <li key={label} className="flex items-center gap-3 text-sm text-white/85">
              <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-white/10">
                <Icon className="h-4 w-4" aria-hidden="true" />
              </span>
              {label}
            </li>
          ))}
        </ul>
      </section>

      <section className="flex flex-1 items-center justify-center bg-surface px-6 py-12">
        <div className="w-full max-w-sm">
          <div className="flex flex-col items-center text-center">
            <ThemedWordmark className="w-72 max-w-full" />

            <h1 className="mt-12 text-3xl font-bold tracking-tight text-ink">
              Bienvenido a <span className="text-primary">Catalog Manager</span>
            </h1>
          </div>

          {user !== null && bootstrap === "password" ? (
            <InitialPasswordForm user={user} onChanged={retry} />
          ) : (
            <>
            <p className="mt-3 text-center text-sm text-muted">
              {withAlternatives
                ? "Inicia sesión para administrar los catálogos de tu organización."
                : "Inicia sesión con tu cuenta de Google para continuar."}
            </p>

            <AlternativeSignIn
              disabled={signingIn || checking}
              onStart={() => {
                setUsedOtherMethod(true);
                setError(null);
                clearAccessDenied();
              }}
            >

            {withAlternatives && (
              <div className="my-6 flex items-center gap-4 text-xs font-semibold uppercase tracking-wide text-muted">
                <span aria-hidden="true" className="h-px flex-1 bg-line" />
                O también puedes
                <span aria-hidden="true" className="h-px flex-1 bg-line" />
              </div>
            )}

            <button
              type="button"
              onClick={handleLogin}
              disabled={signingIn || checking}
              className={`${withAlternatives ? "" : "mt-8 "}flex w-full items-center justify-center gap-3 min-h-12 rounded-md border border-line-strong bg-surface px-5 text-sm font-semibold text-ink transition-colors duration-100 hover:bg-hover disabled:cursor-not-allowed disabled:opacity-60`}
            >
              <GoogleMark />
              {enteringWithGoogle ? "Entrando..." : "Continuar con Google"}
            </button>
            </AlternativeSignIn>
            </>
          )}

          {denied && !error && (
            <Alert tone="danger" className="mt-4">
              {ACCESS_DENIED_MESSAGE}
            </Alert>
          )}

          {user !== null && bootstrap === "error" && !denied && !error && (
            <Alert tone="danger" className="mt-4">
              No se pudo verificar tu acceso. Intenta de nuevo.
            </Alert>
          )}

          {error && (
            <Alert tone="danger" className="mt-4">
              {error}
            </Alert>
          )}
        </div>
      </section>
    </main>
  );
}
