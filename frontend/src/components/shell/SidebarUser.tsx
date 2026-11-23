"use client";

import { usePathname } from "next/navigation";

import { parseShellPath } from "@/components/shell/routes";
import UserAvatar from "@/components/ui/UserAvatar";
import { useAuth } from "@/context/AuthContext";
import { roleDisplayName } from "@/lib/sidebarMenu";
import { effectiveRole } from "@/lib/uiPermissions";

// Usuario al pie del menú lateral (AI DS Sidebar): avatar (isotipo oficial, nunca inicial) + nombre + rol; contraído, solo el avatar con su nombre accesible. Todo sale de la sesión que
// ya existe (Firebase y el usuario de la aplicación): sin llamadas nuevas y sin decidir permisos.
export default function SidebarUser({ collapsed }: { collapsed: boolean }) {
  const { user, appUser } = useAuth();
  const { orgId } = parseShellPath(usePathname());

  if (!user) {
    return null;
  }

  const name = (appUser?.nombre || user.displayName || user.email || "").trim();
  const role = roleDisplayName(effectiveRole(appUser, orgId));
  const label = role ? `${name}, ${role}` : name;

  if (collapsed) {
    return (
      <div className="flex justify-center py-1" title={label}>
        <UserAvatar />

        <span className="sr-only">{label}</span>
      </div>
    );
  }

  return (
    <div className="flex items-center gap-3 px-3 py-1">
      <UserAvatar />

      <div className="min-w-0">
        <p className="truncate text-sm font-medium text-sidebar-fg">{name}</p>

        {role && <p className="truncate text-xs text-sidebar-title">{role}</p>}
      </div>
    </div>
  );
}
