"use client";

import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";

import AutoInsightsLoader from "@/components/ui/AutoInsightsLoader";
import { useAuth } from "@/context/AuthContext";
import { authFetch } from "@/lib/authFetch";
import { entryDestination, entryNeeded } from "@/lib/navigation";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

async function readData<T>(path: string): Promise<T[]> {
  const response = await authFetch(`${API_URL}${path}`);

  if (!response.ok) {
    throw new Error("sin lectura");
  }

  return ((await response.json()) as { data?: T[] }).data ?? [];
}

// Con el MISMO endpoint de siempre (el backend ya filtra por rol). Una organizacion: su Inicio. Un fallo deja el selector.
async function resolveEntry(): Promise<string | null> {
  const organizations = (await readData<{ organizacion_id: string }>("/organizations")).map((item) => item.organizacion_id);

  return entryDestination(organizations);
}

// Solo decide al montarse la aplicacion (inicio de sesion o recarga): pulsar «Inicio» despues muestra el selector sin redirigir.
export default function EntryGate({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { appUser } = useAuth();
  const [pending, setPending] = useState(() => entryNeeded(pathname, appUser?.is_super_admin === true));

  if (pending && pathname !== "/") {
    setPending(false);
  }

  useEffect(() => {
    if (!pending) {
      return;
    }

    let cancelled = false;

    resolveEntry()
      .catch(() => null)
      .then((destination) => {
        if (cancelled) {
          return;
        }

        if (destination) {
          router.replace(destination);
        } else {
          setPending(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [pending, router]);

  if (pending && pathname === "/") {
    return (
      <div aria-busy="true" className="flex min-h-[60vh] items-center justify-center">
        <AutoInsightsLoader size="lg" label="Cargando..." />
      </div>
    );
  }

  return <>{children}</>;
}
