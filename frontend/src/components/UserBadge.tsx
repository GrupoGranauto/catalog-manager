"use client";

import { ChevronDown } from "lucide-react";

import AccountMenu from "@/components/shell/AccountMenu";
import { useShell } from "@/components/shell/ShellContext";
import PendingBadge from "@/components/ui/PendingBadge";
import UserAvatar from "@/components/ui/UserAvatar";
import { useAuth } from "@/context/AuthContext";
import { badgeAriaLabel, shouldShowBadge } from "@/lib/deletionRequestsBadge";

// Menú de usuario de la Topbar: correo de la sesión existente + Configuración y Cerrar sesión.
export default function UserBadge() {
  const { user } = useAuth();
  const { deletionRequestsCount } = useShell();

  if (!user) {
    return null;
  }

  const email = user.email || "";
  const pending = shouldShowBadge(deletionRequestsCount) ? `. ${badgeAriaLabel(deletionRequestsCount)}` : "";

  return (
    <AccountMenu
      label={`${email ? `Menú de usuario, ${email}` : "Menú de usuario"}${pending}`}
      email={email}
      triggerClassName="flex items-center gap-2 rounded-full py-1 pl-1 pr-2 text-sm hover:bg-hover"
    >
      <span className="relative">
        <UserAvatar />
        <PendingBadge count={deletionRequestsCount} className="absolute -right-1.5 -top-1.5" />
      </span>

      <span className="hidden max-w-[14rem] truncate text-ink lg:block">{email}</span>

      <ChevronDown className="hidden h-4 w-4 text-muted sm:block" aria-hidden="true" />
    </AccountMenu>
  );
}
