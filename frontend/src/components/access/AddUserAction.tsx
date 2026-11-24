"use client";

import { UserPlus } from "lucide-react";

import { btnPrimary } from "@/components/ui/buttons";
import { useAuth } from "@/context/AuthContext";
import { canSeeAccessMenu } from "@/lib/accessAdmin";
import { requestAddUser } from "@/lib/accessEvents";

// Acción principal de /accesos (AI DS: va en el Page Header). Mismo permiso que antes (administradores); abre el diálogo de la lista.
export default function AddUserAction() {
  const { appUser } = useAuth();

  if (!canSeeAccessMenu(appUser)) {
    return null;
  }

  return (
    <button type="button" onClick={requestAddUser} className={btnPrimary}>
      <UserPlus className="h-4 w-4" aria-hidden="true" />
      Agregar usuario
    </button>
  );
}
