"use client";

import {
  Archive,
  ChartColumn,
  ChevronDown,
  ClipboardList,
  Columns3,
  Goal,
  Home,
  LayoutDashboard,
  Library,
  Table2,
  Target,
  Upload,
  Users,
  type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";
import { useEffect, useId, useState } from "react";

import BrandLogo from "@/components/shell/BrandLogo";
import { parseShellPath } from "@/components/shell/routes";
import { useShell } from "@/components/shell/ShellContext";
import SidebarCatalogsMenu from "@/components/shell/SidebarCatalogsMenu";
import SidebarUser from "@/components/shell/SidebarUser";
import LinkPendingHint from "@/components/ui/LinkPendingHint";
import ThemedBrandMark from "@/components/ui/ThemedBrandMark";
import { useAuth } from "@/context/AuthContext";
import { organizationAnalytics, organizationHome, toggleOrganization } from "@/lib/navigation";
import { plansUiEnabled } from "@/lib/objectivePlans";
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
  // Organización dueña de los elementos (para el submenú de catálogos).
  organizationId?: string;
  // Varias organizaciones: se dibujan como acordeón en lugar de elementos.
  accordion?: string[];
}

// Administración (Accesos, Solicitudes de borrado) y los ajustes personales viven en Configuración, que se abre desde el perfil del pie.
// El control de contraer/expandir vive en el Header (AI DS: botón del sidebar a la izquierda del header), no en el menú.
export default function Sidebar({
  onNavigate,
  collapsed = false,
}: {
  onNavigate?: () => void;
  // Solo escritorio: el menú del móvil nunca se contrae.
  collapsed?: boolean;
}) {
  const pathname = usePathname();
  const orgTab = useSearchParams()?.get("tab");
  const onPlansTab = orgTab === "plans";
  const onObjectivesTab = orgTab === "objectives";
  const { appUser } = useAuth();
  const { organizationNames, labels, catalogs, refreshCatalogs, organizationPlans, refreshPlans } = useShell();

  const { orgId, catalogId, afterOrg, afterCatalog } = parseShellPath(pathname);

  // Organizaciones autorizadas (GET /organizations ya filtra por rol). Con una, su menú está desde el inicio; con varias, un acordeón con una abierta a la vez.
  const organizationIds = Object.keys(organizationNames);
  const useAccordion = organizationIds.length > 1 && !collapsed;
  const shownOrgId = orgId ?? (organizationIds.length === 1 ? organizationIds[0] : null);
  const [openOrg, setOpenOrg] = useState<string | null>(orgId);
  const [seenOrg, setSeenOrg] = useState<string | null>(orgId);
  const accordionId = useId();

  if (orgId !== seenOrg) {
    setSeenOrg(orgId);

    if (orgId) {
      setOpenOrg(orgId);
    }
  }

  const visibleOrgId = useAccordion ? openOrg : shownOrgId;

  // Catálogos del submenú: los publica la página de la organización (sin llamada nueva). Si se entra directo a otra ruta de la organización, una sola lectura del MISMO endpoint existente
  // (el backend ya filtra por rol). Un fallo no rompe el menú: «Catálogos» queda sin hijos.
  const orgCatalogs = visibleOrgId ? catalogs[visibleOrgId] : undefined;
  const publishedByPage = visibleOrgId !== null && visibleOrgId === orgId && afterOrg.length === 0;

  useEffect(() => {
    if (!visibleOrgId || orgCatalogs !== undefined || publishedByPage) {
      return;
    }

    void refreshCatalogs(visibleOrgId);
  }, [visibleOrgId, orgCatalogs, publishedByPage, refreshCatalogs]);

  // «Planes» (función apagada por omisión): se consulta al abrir cada organización y al moverse por sus planes (un plan recién creado aparece sin recargar).
  const inPlanRoute = afterOrg[0] === "objective-plans";

  useEffect(() => {
    if (plansUiEnabled() && visibleOrgId) {
      void refreshPlans(visibleOrgId);
    }
  }, [visibleOrgId, inPlanRoute, refreshPlans]);

  // Una sola organizacion: «Inicio» es su dashboard. Varias: «Inicio» es el resumen general con el selector y cada organizacion tiene su «Resumen de organización».
  const singleOrgId = organizationIds.length === 1 ? organizationIds[0] : null;
  const homeHref = singleOrgId ? organizationHome(singleOrgId) : "/";

  const sections: NavSection[] = [
    {
      items: [
        {
          label: "Inicio",
          href: homeHref,
          icon: Home,
          active: pathname === "/" || pathname === "/organizations/new" || (singleOrgId !== null && pathname === homeHref),
        },
      ],
    },
  ];

  function organizationItems(organizationId: string): NavItem[] {
    const orgBase = `/organizations/${organizationId}`;
    const here = organizationId === orgId;
    const inInactive = here && afterOrg[0] === "catalogs" && afterOrg[1] === "inactive";
    const role = effectiveRole(appUser, organizationId);

    const items: NavItem[] = [];

    if (organizationId !== singleOrgId) {
      items.push({
        label: "Resumen de organización",
        href: organizationHome(organizationId),
        icon: LayoutDashboard,
        active: here && afterOrg[0] === "dashboard",
      });
    }

    items.push(
      {
        label: "Catálogos",
        href: orgBase,
        icon: Library,
        isCatalogs: true,
        active:
          here &&
          !catalogId &&
          !inInactive &&
          ((afterOrg.length === 0 && !onPlansTab && !onObjectivesTab) ||
            (afterOrg[0] === "catalogs" && afterOrg[1] === "new")),
      },
      {
        label: "Análisis y estadísticas",
        href: organizationAnalytics(organizationId),
        icon: ChartColumn,
        active: here && afterOrg[0] === "analytics",
      }
    );

    if (plansUiEnabled() && organizationPlans[organizationId]) {
      items.push({
        label: "Planes",
        href: `${orgBase}?tab=plans`,
        icon: Target,
        active: here && ((afterOrg.length === 0 && onPlansTab) || afterOrg[0] === "objective-plans"),
      });
      items.push({
        label: "Objetivos",
        href: `${orgBase}?tab=objectives`,
        icon: Goal,
        active: here && afterOrg.length === 0 && onObjectivesTab,
      });
    }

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
          active: here && afterOrg[0] === "roles",
        },
        {
          label: "Auditoría",
          href: `${orgBase}/audit`,
          icon: ClipboardList,
          active: here && afterOrg[0] === "audit",
        }
      );
    }

    return items;
  }

  if (useAccordion) {
    sections.push({ title: "Organizaciones", items: [], accordion: organizationIds });
  } else if (shownOrgId) {
    sections.push({
      title: organizationNames[shownOrgId] || "Organización",
      items: organizationItems(shownOrgId),
      organizationId: shownOrgId,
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

  function renderItem(item: NavItem, ownerId: string | undefined) {
    const Icon = item.icon;

    if (item.isCatalogs && ownerId) {
      return (
        <li key={item.href}>
          <SidebarCatalogsMenu
            organizationId={ownerId}
            href={item.href}
            active={item.active}
            catalogs={catalogs[ownerId] ?? []}
            activeCatalogId={ownerId === orgId ? catalogId : null}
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
          data-tooltip={collapsed ? item.label : undefined}
          data-tooltip-side="right"
          className={`relative flex items-center rounded-md py-2.5 text-sm font-medium transition-colors duration-100 ${
            collapsed ? "justify-center" : "gap-3 px-3"
          } ${
            item.active
              ? "bg-sidebar-active text-sidebar-active-fg before:absolute before:left-0 before:top-1.5 before:bottom-1.5 before:w-[3px] before:rounded-full before:bg-accent"
              : "text-sidebar-muted hover:bg-sidebar-hover hover:text-sidebar-fg"
          }`}
        >
          <Icon className="h-5 w-5 shrink-0" strokeWidth={1.75} aria-hidden="true" />
          {!collapsed && <span className="truncate">{item.label}</span>}

          {/* Navegacion pendiente de ESTE enlace (entre el clic y la primera respuesta de la ruta). */}
          <LinkPendingHint className={`absolute top-1/2 -translate-y-1/2 ${collapsed ? "left-0.5" : "right-2"}`} />
        </Link>
      </li>
    );
  }

  const organizationName = orgId ? organizationNames[orgId] : undefined;

  return (
    <div className="relative h-full">
      <div data-sidebar-surface className="flex h-full flex-col overflow-hidden bg-sidebar-gradient text-sidebar-fg">
        {/* Tres zonas: marca (fija), navegación (con scroll) y pie (fijo). */}
        <div
          className={`flex shrink-0 pt-5 ${
            collapsed ? "flex-col items-center px-2 pb-4" : "justify-center px-4 pb-4"
          }`}
        >
          {collapsed ? (
            <Link key="mark" href="/" onClick={onNavigate} aria-label="Catalog Manager, ir al inicio" className="flex rounded-md">
              <ThemedBrandMark className="w-9" onDark />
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

              <span className="mt-3 block pl-[0.25em] text-center text-xs font-semibold uppercase tracking-[0.25em] text-sidebar-title">
                Catalog Manager
              </span>
            </Link>
          )}
        </div>

      <nav
        aria-label="Navegación principal"
        className={`relative min-h-0 flex-1 space-y-6 overflow-y-auto pb-6 [scrollbar-color:color-mix(in_srgb,var(--ai-sidebar-text-active)_45%,transparent)_transparent] [scrollbar-width:thin] ${collapsed ? "px-2" : "px-3"}`}
      >
        {sections.map((section, index) => (
          <div key={index}>
            {section.title &&
              (collapsed ? (
                <div className="mx-2 mb-2 border-t border-sidebar-line" aria-hidden="true" />
              ) : (
                <p
                  className="mb-2 truncate px-3 text-xs font-semibold uppercase tracking-wider text-sidebar-title"
                  data-tooltip={section.title}
                >
                  {section.title}
                </p>
              ))}

            <ul className="space-y-1">
              {section.accordion?.map((id) => {
                const expanded = openOrg === id;
                const name = organizationNames[id] || "Organización";
                const panelId = `${accordionId}-${id}`;

                return (
                  <li key={id}>
                    <div className="flex items-center rounded-md text-sidebar-muted transition-colors duration-100 hover:bg-sidebar-hover hover:text-sidebar-fg">
                      <Link href={`/organizations/${id}`} onClick={onNavigate} data-tooltip={name} className="min-w-0 flex-1 truncate px-3 py-2.5 text-sm font-medium">
                        {name}
                      </Link>

                      <button
                        type="button"
                        onClick={() => setOpenOrg(toggleOrganization(openOrg, id))}
                        aria-expanded={expanded}
                        aria-controls={panelId}
                        aria-label={`${expanded ? "Ocultar" : "Mostrar"} ${name}`}
                        className="mr-1.5 rounded-md p-1.5 transition hover:bg-sidebar-hover hover:text-sidebar-fg"
                      >
                        <ChevronDown className={`h-4 w-4 transition-transform duration-100 ${expanded ? "rotate-180" : ""}`} aria-hidden="true" />
                      </button>
                    </div>

                    <ul id={panelId} hidden={!expanded} className="ml-2 mt-1 space-y-1">
                      {expanded && organizationItems(id).map((item) => renderItem(item, id))}
                    </ul>
                  </li>
                );
              })}

              {section.items.map((item) => renderItem(item, section.organizationId))}
            </ul>
          </div>
        ))}
      </nav>

        {/* Usuario al pie (AI DS): divisor + avatar con isotipo + nombre y rol. */}
        <div className={`shrink-0 border-t border-sidebar-line py-3 ${collapsed ? "px-2" : "px-3"}`}>
          <SidebarUser collapsed={collapsed} onNavigate={onNavigate} />
        </div>
      </div>
    </div>
  );
}
