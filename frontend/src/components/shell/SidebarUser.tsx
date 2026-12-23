"use client";

import { usePathname } from "next/navigation";
import { useState } from "react";

import ProfileDialog from "@/components/shell/ProfileDialog";
import { parseShellPath } from "@/components/shell/routes";
import UserAvatar from "@/components/ui/UserAvatar";
import { useAuth } from "@/context/AuthContext";
import { roleDisplayName } from "@/lib/sidebarMenu";
import { effectiveRole } from "@/lib/uiPermissions";
import { useMyProfile } from "@/lib/useMyProfile";

// Usuario al pie del menú lateral (AI DS Sidebar): foto (o el isotipo oficial, nunca inicial) + nombre + puesto (o el rol, si no tiene puesto); contraído, solo el avatar con su nombre
// accesible. Al pulsarlo abre «Mi perfil». No decide permisos.
export default function SidebarUser({ collapsed }: { collapsed: boolean }) {
  const { user, appUser } = useAuth();
  const { orgId } = parseShellPath(usePathname());
  const profile = useMyProfile();
  const [open, setOpen] = useState(false);

  if (!user) {
    return null;
  }

  const name = (profile?.nombre || appUser?.nombre || user.displayName || user.email || "").trim();
  const detail = profile?.puesto || roleDisplayName(effectiveRole(appUser, orgId));
  const label = detail ? `${name}, ${detail}` : name;

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        data-tooltip={collapsed ? label : undefined}
        data-tooltip-side="right"
        aria-label={`Mi perfil: ${label}`}
        aria-haspopup="dialog"
        className={`flex w-full items-center rounded-md py-1 text-left transition-colors duration-100 hover:bg-sidebar-hover ${collapsed ? "justify-center" : "gap-3 px-3"}`}
      >
        <UserAvatar photo={profile?.foto} />

        {!collapsed && (
          <span className="block min-w-0">
            <span className="block truncate text-sm font-medium text-sidebar-fg">{name}</span>

            {detail && <span className="block truncate text-xs text-sidebar-title">{detail}</span>}
          </span>
        )}
      </button>

      <ProfileDialog open={open} profile={profile} onClose={() => setOpen(false)} />
    </>
  );
}
