"use client";

import { signOut } from "firebase/auth";
import { signOutSafely } from "@/lib/signOut";
import Image from "next/image";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, type ReactNode } from "react";

import AppShell from "@/components/shell/AppShell";
import AutoInsightsLoader from "@/components/ui/AutoInsightsLoader";
import { useAuth } from "@/context/AuthContext";
import { authView, LOGIN_PATH } from "@/lib/accessGate";
import { auth } from "@/lib/firebase";

const PUBLIC_PATHS = ["/login"];

function Splash({ children }: { children: ReactNode }) {
  return (
    <main className="flex min-h-screen flex-col items-center justify-center gap-4 bg-background px-6 text-center">
      <Image
        src="/brand/auto-insights-icon-purple.png"
        alt=""
        width={512}
        height={452}
        unoptimized
        className="h-auto w-12 animate-pulse"
      />

      {children}
    </main>
  );
}

export default function RequireAuth({
  children,
}: {
  children: ReactNode;
}) {
  const { user, initialized, bootstrap, retry } = useAuth();
  const router = useRouter();
  const pathname = usePathname();

  const isPublicPath = PUBLIC_PATHS.includes(pathname);

  // "app" = autorizado en Catalog Manager. Estar autenticado por Firebase no basta para ver la aplicación.
  const view = authView({
    initialized,
    hasFirebaseUser: user !== null,
    bootstrap,
  });

  useEffect(() => {
    if (view === "login" && !isPublicPath) {
      router.replace(LOGIN_PATH);
    }
  }, [view, isPublicPath, router]);

  if (isPublicPath) {
    return <>{children}</>;
  }

  if (view === "loading") {
    return (
      <main aria-busy="true" className="flex min-h-screen flex-col items-center justify-center bg-background px-6 text-center">
        <AutoInsightsLoader size="lg" label="Cargando..." />
      </main>
    );
  }

  if (view === "error") {
    return (
      <Splash>
        <p className="text-sm text-muted">
          No se pudo verificar tu acceso. Intenta de nuevo.
        </p>

        <div className="flex gap-3">
          <button
            type="button"
            onClick={retry}
            className="rounded-md bg-primary px-4 py-2 text-sm font-medium text-on-primary"
          >
            Reintentar
          </button>

          <button
            type="button"
            onClick={() => void signOutSafely(() => signOut(auth))}
            className="rounded-md border border-line-strong px-4 py-2 text-sm font-medium text-ink"
          >
            Cerrar sesión
          </button>
        </div>
      </Splash>
    );
  }

  if (view !== "app") {
    return null;
  }

  return <AppShell>{children}</AppShell>;
}
