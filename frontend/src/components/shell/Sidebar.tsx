"use client";

import {
  Archive,
  ClipboardList,
  Columns3,
  Home,
  KeyRound,
  Library,
  LogOut,
  PanelLeftClose,
  PanelLeftOpen,
  Settings,
  Table2,
  Trash2,
  Upload,
  Users,
  type LucideIcon,
} from "lucide-react";
import { signOut } from "firebase/auth";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";

import BrandLogo from "@/components/shell/BrandLogo";
import { parseShellPath } from "@/components/shell/routes";
import SettingsDialog from "@/components/shell/SettingsDialog";
import { useShell } from "@/components/shell/ShellContext";
import SidebarCatalogsMenu from "@/components/shell/SidebarCatalogsMenu";
import OrgAvatar from "@/components/ui/OrgAvatar";
import { useAuth } from "@/context/AuthContext";
import { canSeeAccessMenu } from "@/lib/accessAdmin";
import { auth } from "@/lib/firebase";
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

// Control flotante discreto para contraer/expandir el menú (solo escritorio). Expandido: sobre el borde derecho del menú (mitad dentro, mitad fuera); contraído: dentro del menú,
// bajo el avatar. Es SIEMPRE el mismo elemento (solo cambian sus clases de posición), con un único <button> nativo: Enter y Espacio funcionan y el foco no se pierde.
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
      className={`absolute z-10 flex h-9 w-9 items-center justify-center rounded-lg border border-line bg-surface text-primary shadow-sm transition-colors hover:bg-primary-soft ${
        collapsed ? "left-1/2 top-[76px] -translate-x-1/2" : "-right-[18px] top-6"
      }`}
    >
      <Icon className="h-4 w-4" aria-hidden="true" />
    </button>
  );
}

// Acción del pie del menú (Ajustes, Cerrar sesión): como un elemento de navegación; contraído, solo el icono con tooltip y etiqueta accesible.
function FooterButton({
  icon: Icon,
  label,
  collapsed,
  haspopup = false,
  onClick,
}: {
  icon: LucideIcon;
  label: string;
  collapsed: boolean;
  haspopup?: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={collapsed ? label : undefined}
      title={collapsed ? label : undefined}
      aria-haspopup={haspopup ? "dialog" : undefined}
      className={`flex w-full items-center rounded-lg py-2 text-sm font-medium text-sidebar-muted transition hover:bg-sidebar-hover hover:text-sidebar-fg ${
        collapsed ? "justify-center" : "gap-3 px-3"
      }`}
    >
      <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
      {!collapsed && <span className="truncate">{label}</span>}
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
  const { organizationNames, organizationColors, labels, catalogs, refreshCatalogs } = useShell();
  const [settingsOpen, setSettingsOpen] = useState(false);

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

  // Avatar del menú contraído: iniciales y colores de la organización actual (sin organización: Catalog Manager con los colores predeterminados).
  const avatarOrganization = {
    nombre: organizationName ?? "Catalog Manager",
    ...(orgId ? organizationColors[orgId] : undefined),
  };

  return (
    <div className="relative h-full">
      <div className="flex h-full flex-col overflow-hidden border-r border-sidebar-line bg-sidebar text-sidebar-fg">
        {/* Tres zonas: marca (fija), navegación (con scroll) y pie (fijo). */}
        <div
          className={`flex shrink-0 pt-5 ${
            collapsed ? "flex-col items-center px-2 pb-16" : "justify-center px-4 pb-4"
          }`}
        >
          {collapsed ? (
            <Link
              key="avatar"
              href="/"
              onClick={onNavigate}
              aria-label="Catalog Manager, ir al inicio"
              title={organizationName ?? "Catalog Manager"}
              className="rounded-lg"
            >
              <OrgAvatar organization={avatarOrganization} size="sm" />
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

              <span className="mt-3 block pl-[0.25em] text-center text-[11px] font-semibold uppercase tracking-[0.25em] text-sidebar-muted">
                Catalog Manager
              </span>
            </Link>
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
                <div className="mx-2 mb-2 border-t border-sidebar-line" aria-hidden="true" />
              ) : (
                <p
                  className="mb-2 truncate px-3 text-[11px] font-semibold uppercase tracking-wider text-sidebar-muted"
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
                          ? "bg-sidebar-active text-sidebar-active-fg before:absolute before:left-0 before:top-1.5 before:bottom-1.5 before:w-[3px] before:rounded-full before:bg-primary"
                          : "text-sidebar-muted hover:bg-sidebar-hover hover:text-sidebar-fg"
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

        {/* Pie fijo: no lo empuja la lista de catálogos. Disponible para cualquier usuario autenticado (Ajustes solo cambia la apariencia). */}
        <div className={`shrink-0 space-y-1 border-t border-sidebar-line py-3 ${collapsed ? "px-2" : "px-3"}`}>
          <FooterButton icon={Settings} label="Ajustes" collapsed={collapsed} haspopup onClick={() => setSettingsOpen(true)} />

          <FooterButton icon={LogOut} label="Cerrar sesión" collapsed={collapsed} onClick={() => void signOut(auth)} />
        </div>
      </div>

      {/* Mismo elemento en ambos estados: solo cambian sus clases (posición), así el foco del teclado no se pierde al contraer o expandir. */}
      {onToggleCollapsed && (
        <ToggleButton collapsed={collapsed} onToggle={onToggleCollapsed} />
      )}

      <SettingsDialog open={settingsOpen} onClose={() => setSettingsOpen(false)} />
    </div>
  );
}
