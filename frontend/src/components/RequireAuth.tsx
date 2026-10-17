"use client";

import Image from "next/image";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, type ReactNode } from "react";

import { useAuth } from "@/context/AuthContext";
import AppShell from "@/components/shell/AppShell";

const PUBLIC_PATHS = ["/login"];

export default function RequireAuth({
  children,
}: {
  children: ReactNode;
}) {
  const { user, loading } = useAuth();
  const router = useRouter();
  const pathname = usePathname();

  const isPublicPath = PUBLIC_PATHS.includes(pathname);

  useEffect(() => {
    if (!loading && !user && !isPublicPath) {
      router.push("/login");
    }
  }, [loading, user, isPublicPath, router]);

  if (isPublicPath) {
    return <>{children}</>;
  }

  if (loading) {
    return (
      <main className="flex min-h-screen flex-col items-center justify-center gap-4 bg-background">
        <Image
          src="/brand/auto-insights-icon-purple.png"
          alt=""
          width={512}
          height={452}
          unoptimized
          className="h-auto w-12 animate-pulse"
        />

        <p className="text-sm text-muted">Cargando...</p>
      </main>
    );
  }

  if (!user) {
    return null;
  }

  return <AppShell>{children}</AppShell>;
}
