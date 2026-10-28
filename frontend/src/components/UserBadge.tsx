"use client";

import { signOut } from "firebase/auth";
import { ChevronDown, LogOut } from "lucide-react";
import { useEffect, useState } from "react";

import { useAuth } from "@/context/AuthContext";
import { auth } from "@/lib/firebase";

// Menú de usuario de la Topbar: correo de la sesión existente + cerrar sesión.
export default function UserBadge() {
  const { user } = useAuth();
  const [open, setOpen] = useState(false);

  useEffect(() => {
    if (!open) {
      return;
    }

    function handleKey(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setOpen(false);
      }
    }

    window.addEventListener("keydown", handleKey);

    return () => window.removeEventListener("keydown", handleKey);
  }, [open]);

  if (!user) {
    return null;
  }

  const email = user.email || "";
  const initial = (user.displayName || email || "?").charAt(0).toUpperCase();

  return (
    <div className="relative">
      <button
        type="button"
        onClick={() => setOpen((current) => !current)}
        aria-haspopup="menu"
        aria-expanded={open}
        className="flex items-center gap-2 rounded-full py-1 pl-1 pr-2 text-sm hover:bg-hover"
      >
        <span className="flex h-8 w-8 items-center justify-center rounded-full bg-primary text-sm font-semibold text-on-primary">
          {initial}
        </span>

        <span className="hidden max-w-[14rem] truncate text-ink sm:block">
          {email}
        </span>

        <ChevronDown className="h-4 w-4 text-muted" aria-hidden="true" />
      </button>

      {open && (
        <>
          <div
            className="fixed inset-0 z-40"
            onClick={() => setOpen(false)}
          />

          <div
            role="menu"
            className="absolute right-0 z-50 mt-2 w-60 rounded-lg border border-line bg-surface p-1.5 shadow-ai-2"
          >
            <p className="truncate px-3 py-2 text-xs text-muted">{email}</p>

            <button
              type="button"
              role="menuitem"
              onClick={() => signOut(auth)}
              className="flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm font-medium text-ink hover:bg-hover"
            >
              <LogOut className="h-4 w-4 text-muted" aria-hidden="true" />
              Cerrar sesión
            </button>
          </div>
        </>
      )}
    </div>
  );
}
