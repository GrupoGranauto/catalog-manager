"use client";

import {
  Archive,
  ClipboardList,
  Columns3,
  Home,
  KeyRound,
  Library,
  Table2,
  Trash2,
  Upload,
  Users,
  type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";

import BrandLogo from "@/components/shell/BrandLogo";
import { parseShellPath } from "@/components/shell/routes";
import { useShell } from "@/components/shell/ShellContext";
import { useAuth } from "@/context/AuthContext";
import { canSeeAccessMenu } from "@/lib/accessAdmin";
import { canImportRecords, canManageCatalog, canViewFieldConfiguration, effectiveRole } from "@/lib/uiPermissions";

interface NavItem {
  label: string;
  href: string;
  icon: LucideIcon;
  active: boolean;
}

interface NavSection {
  title?: string;
  items: NavItem[];
}

export default function Sidebar({ onNavigate }: { onNavigate?: () => void }) {
  const pathname = usePathname();
  const { appUser } = useAuth();
  const { organizationNames, labels } = useShell();

  const { orgId, catalogId, afterOrg, afterCatalog } = parseShellPath(pathname);

  const sections: NavSection[] = [
    {
      items: [
        {
          label: "Inicio",
          href: "/",
          icon: Home,
          active: pathname === "/" || pathname === "/organizations/new",
        },
      ],
    },
  ];

  // Administracion global de accesos: ADMIN y SUPER_ADMIN (`can_manage_access` lo calcula el backend; VIEWER y EDITOR no lo ven).
  if (canSeeAccessMenu(appUser)) {
    sections[0].items.push({
      label: "Accesos",
      href: "/accesos",
      icon: KeyRound,
      active: pathname === "/accesos" || pathname.startsWith("/accesos/"),
    });
  }

  // Vistas globales (entre organizaciones): solo SUPER_ADMIN, como en el backend.
  if (appUser?.is_super_admin) {
    sections[0].items.push({
      label: "Solicitudes de borrado",
      href: "/deletion-requests",
      icon: Trash2,
      active: pathname === "/deletion-requests",
    });
  }

  if (orgId) {
    const orgBase = `/organizations/${orgId}`;
    const inInactive = afterOrg[0] === "catalogs" && afterOrg[1] === "inactive";
    const role = effectiveRole(appUser, orgId);

    const items: NavItem[] = [
      {
        label: "Catálogos",
        href: orgBase,
        icon: Library,
        active:
          !catalogId &&
          !inInactive &&
          (afterOrg.length === 0 ||
            (afterOrg[0] === "catalogs" && afterOrg[1] === "new")),
      },
    ];

    // Catálogos inactivos es administración del catálogo: solo ADMIN y SUPER_ADMIN (rol efectivo de la sesión; el backend autoriza cada petición).
    if (canManageCatalog(role)) {
      items.push({
        label: "Catálogos inactivos",
        href: `${orgBase}/catalogs/inactive`,
        icon: Archive,
        active: inInactive,
      });
    }

    // Mismas reglas de visibilidad que hoy (SuperAdminOnly).
    if (appUser?.is_super_admin) {
      items.push(
        {
          label: "Roles y usuarios",
          href: `${orgBase}/roles`,
          icon: Users,
          active: afterOrg[0] === "roles",
        },
        {
          label: "Auditoría",
          href: `${orgBase}/audit`,
          icon: ClipboardList,
          active: afterOrg[0] === "audit",
        }
      );
    }

    sections.push({
      title: organizationNames[orgId] || "Organización",
      items,
    });
  }

  if (orgId && catalogId) {
    const catalogBase = `/organizations/${orgId}/catalogs/${catalogId}`;
    const section = afterCatalog[0];

    sections.push({
      title: labels[`catalog:${catalogId}`] || "Catálogo",
      items: [
        {
          label: "Registros",
          href: catalogBase,
          icon: Table2,
          active:
            afterCatalog.length === 0 ||
            section === "new" ||
            section === "records",
        },
        // Campos es configuración del catálogo: VIEWER (solo lectura y descarga) no lo ve.
        ...(canViewFieldConfiguration(effectiveRole(appUser, orgId))
          ? [
              {
                label: "Campos",
                href: `${catalogBase}/fields`,
                icon: Columns3,
                active: section === "fields",
              },
            ]
          : []),
        // Importar modifica registros: VIEWER (solo lectura) no lo ve.
        ...(canImportRecords(effectiveRole(appUser, orgId))
          ? [
              {
                label: "Importar",
                href: `${catalogBase}/import`,
                icon: Upload,
                active: section === "import",
              },
            ]
          : []),
      ],
    });
  }

  return (
    <div className="flex h-full flex-col bg-brand-gradient text-white">
      <div className="px-5 pb-6 pt-6">
        <Link
          href="/"
          onClick={onNavigate}
          aria-label="Catalog Manager, ir al inicio"
          className="block"
        >
          <BrandLogo organizationId={orgId} organizationName={orgId ? organizationNames[orgId] : undefined} />

          <span className="mt-3 block text-[11px] font-semibold uppercase tracking-[0.25em] text-white/70">
            Catalog Manager
          </span>
        </Link>
      </div>

      <nav
        aria-label="Navegación principal"
        className="flex-1 space-y-6 overflow-y-auto px-3 pb-6"
      >
        {sections.map((section, index) => (
          <div key={index}>
            {section.title && (
              <p
                className="mb-2 truncate px-3 text-[11px] font-semibold uppercase tracking-wider text-white/65"
                title={section.title}
              >
                {section.title}
              </p>
            )}

            <ul className="space-y-1">
              {section.items.map((item) => {
                const Icon = item.icon;

                return (
                  <li key={item.href}>
                    <Link
                      href={item.href}
                      onClick={onNavigate}
                      aria-current={item.active ? "page" : undefined}
                      className={`relative flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition ${
                        item.active
                          ? "bg-white/15 text-white before:absolute before:left-0 before:top-1.5 before:bottom-1.5 before:w-[3px] before:rounded-full before:bg-accent"
                          : "text-white/70 hover:bg-white/10 hover:text-white"
                      }`}
                    >
                      <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                      <span className="truncate">{item.label}</span>
                    </Link>
                  </li>
                );
              })}
            </ul>
          </div>
        ))}
      </nav>
    </div>
  );
}
