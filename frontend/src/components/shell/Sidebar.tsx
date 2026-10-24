"use client";

import {
  Archive,
  ClipboardList,
  Columns3,
  Home,
  KeyRound,
  Library,
  PanelLeftClose,
  PanelLeftOpen,
  Table2,
  Trash2,
  Upload,
  Users,
  type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect } from "react";

import BrandLogo from "@/components/shell/BrandLogo";
import { parseShellPath } from "@/components/shell/routes";
import { useShell } from "@/components/shell/ShellContext";
import SidebarCatalogsMenu from "@/components/shell/SidebarCatalogsMenu";
import { useAuth } from "@/context/AuthContext";
import { canSeeAccessMenu } from "@/lib/accessAdmin";
import { initialsOf } from "@/lib/sidebarMenu";
import { canImportRecords, canManageCatalog, canViewFieldConfiguration, effectiveRole } from "@/lib/uiPermissions";

interface NavItem {
  label: string;
  href: string;
  icon: LucideIcon;
  active: boolean;
  // El grupo «Catálogos» se dibuja como submenú (misma ruta y misma visibilidad que antes).
  isCatalogs?: boolean;
}

interface NavSection {
  title?: string;
  items: NavItem[];
}

// Control discreto para contraer/expandir el menú (solo escritorio).
function ToggleButton({ collapsed, onToggle }: { collapsed: boolean; onToggle: () => void }) {
  const Icon = collapsed ? PanelLeftOpen : PanelLeftClose;
  const label = collapsed ? "Expandir menú" : "Contraer menú";

  return (
    <button
      type="button"
      onClick={onToggle}
      aria-label={label}
      title={label}
      aria-expanded={!collapsed}
      aria-controls="app-sidebar"
      className={`shrink-0 rounded-md p-1.5 text-white/60 transition hover:bg-white/10 hover:text-white ${
        collapsed ? "" : "absolute right-2 top-2"
      }`}
    >
      <Icon className="h-4 w-4" aria-hidden="true" />
    </button>
  );
}

export default function Sidebar({
  onNavigate,
  collapsed = false,
  onToggleCollapsed,
}: {
  onNavigate?: () => void;
  // Solo escritorio: el menú del móvil nunca se contrae.
  collapsed?: boolean;
  onToggleCollapsed?: () => void;
}) {
  const pathname = usePathname();
  const { appUser } = useAuth();
  const { organizationNames, labels, catalogs, refreshCatalogs } = useShell();

  const { orgId, catalogId, afterOrg, afterCatalog } = parseShellPath(pathname);

  // Catálogos del submenú: los publica la página de la organización (sin llamada nueva). Si se entra directo a otra ruta de la organización, una sola lectura del MISMO endpoint existente
  // (el backend ya filtra por rol). Un fallo no rompe el menú: «Catálogos» queda sin hijos.
  const orgCatalogs = orgId ? catalogs[orgId] : undefined;
  const publishedByPage = orgId !== null && afterOrg.length === 0;

  useEffect(() => {
    if (!orgId || orgCatalogs !== undefined || publishedByPage) {
      return;
    }

    void refreshCatalogs(orgId);
  }, [orgId, orgCatalogs, publishedByPage, refreshCatalogs]);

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
        isCatalogs: true,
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

  const organizationName = orgId ? organizationNames[orgId] : undefined;

  return (
    <div className="flex h-full flex-col bg-brand-gradient text-white">
      {/* Marca: fija arriba (no se desplaza con la navegación). */}
      {/* El botón de contraer es el MISMO elemento en ambos estados (misma posición en el árbol): así el foco del teclado no se pierde al contraer o expandir. */}
      <div
        className={`flex shrink-0 pb-4 pt-5 ${
          collapsed ? "flex-col items-center gap-3 px-2" : "relative justify-center px-4"
        }`}
      >
        {collapsed ? (
          <Link
            key="avatar"
            href="/"
            onClick={onNavigate}
            aria-label="Catalog Manager, ir al inicio"
            title={organizationName ?? "Catalog Manager"}
            className="flex h-10 w-10 items-center justify-center rounded-lg bg-primary-soft text-sm font-bold text-primary"
          >
            <span aria-hidden="true">{initialsOf(organizationName ?? "Catalog Manager")}</span>
          </Link>
        ) : (
          <Link
            key="brand"
            href="/"
            onClick={onNavigate}
            aria-label="Catalog Manager, ir al inicio"
            className="flex min-w-0 flex-col items-center"
          >
            <BrandLogo organizationId={orgId} organizationName={organizationName} />

            <span className="mt-3 block pl-[0.25em] text-center text-[11px] font-semibold uppercase tracking-[0.25em] text-white/70">
              Catalog Manager
            </span>
          </Link>
        )}

        {onToggleCollapsed && (
          <ToggleButton collapsed={collapsed} onToggle={onToggleCollapsed} />
        )}
      </div>

      <nav
        aria-label="Navegación principal"
        className={`min-h-0 flex-1 space-y-6 overflow-y-auto pb-6 ${collapsed ? "px-2" : "px-3"}`}
      >
        {sections.map((section, index) => (
          <div key={index}>
            {section.title &&
              (collapsed ? (
                <div className="mx-2 mb-2 border-t border-white/10" aria-hidden="true" />
              ) : (
                <p
                  className="mb-2 truncate px-3 text-[11px] font-semibold uppercase tracking-wider text-white/65"
                  title={section.title}
                >
                  {section.title}
                </p>
              ))}

            <ul className="space-y-1">
              {section.items.map((item) => {
                const Icon = item.icon;

                if (item.isCatalogs && orgId) {
                  return (
                    <li key={item.href}>
                      <SidebarCatalogsMenu
                        organizationId={orgId}
                        href={item.href}
                        active={item.active}
                        catalogs={orgCatalogs ?? []}
                        activeCatalogId={catalogId}
                        collapsed={collapsed}
                        onNavigate={onNavigate}
                      />
                    </li>
                  );
                }

                return (
                  <li key={item.href}>
                    <Link
                      href={item.href}
                      onClick={onNavigate}
                      aria-current={item.active ? "page" : undefined}
                      aria-label={collapsed ? item.label : undefined}
                      title={collapsed ? item.label : undefined}
                      className={`relative flex items-center rounded-lg py-2 text-sm font-medium transition ${
                        collapsed ? "justify-center" : "gap-3 px-3"
                      } ${
                        item.active
                          ? "bg-white/15 text-white before:absolute before:left-0 before:top-1.5 before:bottom-1.5 before:w-[3px] before:rounded-full before:bg-accent"
                          : "text-white/70 hover:bg-white/10 hover:text-white"
                      }`}
                    >
                      <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                      {!collapsed && <span className="truncate">{item.label}</span>}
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
