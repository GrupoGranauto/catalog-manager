"use client";

import { signOut } from "firebase/auth";
import { signOutSafely } from "@/lib/signOut";
import { ChevronDown, LogOut } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import UserAvatar from "@/components/ui/UserAvatar";
import { useAuth } from "@/context/AuthContext";
import { auth } from "@/lib/firebase";
import { requestLeave } from "@/lib/unsavedChanges";

// Menú de usuario de la Topbar: correo de la sesión existente + cerrar sesión.
export default function UserBadge() {
  const { user } = useAuth();
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const itemRef = useRef<HTMLButtonElement>(null);
  // Abierto con teclado (click sin puntero): el foco entra al menú.
  const focusItem = useRef(false);

  useEffect(() => {
    if (!open) {
      return;
    }

    if (focusItem.current) {
      itemRef.current?.focus();
    }

    function handleKey(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setOpen(false);
        triggerRef.current?.focus();
      } else if (event.key === "Tab") {
        setOpen(false);
      } else if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
        // Un solo ítem: las flechas lo enfocan.
        event.preventDefault();
        itemRef.current?.focus();
      }
    }

    window.addEventListener("keydown", handleKey);

    return () => window.removeEventListener("keydown", handleKey);
  }, [open]);

  if (!user) {
    return null;
  }

  const email = user.email || "";

  return (
    <div className="relative">
      <button
        ref={triggerRef}
        type="button"
        onClick={(event) => {
          focusItem.current = event.detail === 0;
          setOpen((current) => !current);
        }}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={email ? `Menú de usuario, ${email}` : "Menú de usuario"}
        className="flex items-center gap-2 rounded-full py-1 pl-1 pr-2 text-sm hover:bg-hover"
      >
        <UserAvatar />

        <span className="hidden max-w-[14rem] truncate text-ink lg:block">
          {email}
        </span>

        <ChevronDown className="hidden h-4 w-4 text-muted sm:block" aria-hidden="true" />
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
              ref={itemRef}
              type="button"
              role="menuitem"
              onClick={() => requestLeave(() => void signOutSafely(() => signOut(auth)))}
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
