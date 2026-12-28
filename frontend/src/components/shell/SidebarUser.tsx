"use client";

import { usePathname } from "next/navigation";

import AccountMenu from "@/components/shell/AccountMenu";
import { parseShellPath } from "@/components/shell/routes";
import { useShell } from "@/components/shell/ShellContext";
import PendingBadge from "@/components/ui/PendingBadge";
import UserAvatar from "@/components/ui/UserAvatar";
import { useAuth } from "@/context/AuthContext";
import { badgeAriaLabel, shouldShowBadge } from "@/lib/deletionRequestsBadge";
import { roleDisplayName } from "@/lib/sidebarMenu";
import { effectiveRole } from "@/lib/uiPermissions";
import { useMyProfile } from "@/lib/useMyProfile";

// Usuario al pie del menú lateral (AI DS Sidebar): foto (o el isotipo oficial, nunca inicial) + nombre + puesto (o el rol, si no tiene puesto); contraído, solo el avatar con su nombre
// accesible. Al pulsarlo abre el menú con Configuración y Cerrar sesión. No decide permisos (el contador solo existe para SUPER_ADMIN: lo lee el contexto del shell).
export default function SidebarUser({ collapsed, onNavigate }: { collapsed: boolean; onNavigate?: () => void }) {
  const { user, appUser } = useAuth();
  const { orgId } = parseShellPath(usePathname());
  const { deletionRequestsCount } = useShell();
  const profile = useMyProfile();

  if (!user) {
    return null;
  }

  const name = (profile?.nombre || appUser?.nombre || user.displayName || user.email || "").trim();
  const detail = profile?.puesto || roleDisplayName(effectiveRole(appUser, orgId));
  const pending = shouldShowBadge(deletionRequestsCount) ? `. ${badgeAriaLabel(deletionRequestsCount)}` : "";
  const label = `${detail ? `${name}, ${detail}` : name}${pending}`;

  return (
    <AccountMenu
      label={`Menú de usuario: ${label}`}
      tooltip={collapsed ? label : undefined}
      email={user.email || ""}
      onNavigate={onNavigate}
      triggerClassName={`flex w-full items-center rounded-md py-1 text-left transition-colors duration-100 hover:bg-sidebar-hover ${collapsed ? "justify-center" : "gap-3 px-3"}`}
    >
      <span className="relative shrink-0">
        <UserAvatar photo={profile?.foto} />

        {collapsed && <PendingBadge count={deletionRequestsCount} className="absolute -right-1.5 -top-1.5" />}
      </span>

      {!collapsed && (
        <>
          <span className="block min-w-0 flex-1">
            <span className="block truncate text-sm font-medium text-sidebar-fg">{name}</span>

            {detail && <span className="block truncate text-xs text-sidebar-title">{detail}</span>}
          </span>

          <PendingBadge count={deletionRequestsCount} />
        </>
      )}
    </AccountMenu>
  );
}
