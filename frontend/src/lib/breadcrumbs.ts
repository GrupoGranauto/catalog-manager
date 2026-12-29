import { parseShellPath } from "@/components/shell/routes";

export interface Crumb {
  label: string;
  href?: string;
}

export interface BreadcrumbContext {
  // Nombres ya conocidos por el shell (sin llamadas nuevas): organizaciones por id y etiquetas registradas por las páginas (`catalog:<id>`, `user:<id>`).
  organizationNames: Record<string, string>;
  labels: Record<string, string>;
}

const ORG_PAGES: Record<string, string> = {
  edit: "Configuración",
  roles: "Roles y usuarios",
  audit: "Auditoría",
  dashboard: "Inicio",
  analytics: "Análisis y estadísticas",
};

// Migas de pan de una ruta (AI DS Page Header): función pura, sin rendering ni efectos. Las páginas de PRIMER NIVEL (Inicio, Accesos, Solicitudes de borrado) no llevan migas: devuelve
// una lista vacía. Las rutas de una organización parten de «Organizaciones». El último elemento es la página actual (sin enlace).
export function buildBreadcrumbs(pathname: string, context: BreadcrumbContext): Crumb[] {
  const { organizationNames, labels } = context;
  const { orgId, catalogId, afterOrg, afterCatalog } = parseShellPath(pathname);

  if (pathname.startsWith("/accesos/")) {
    let userId = pathname.split("/")[2] ?? "";

    try {
      userId = decodeURIComponent(userId);
    } catch {
      // una URL con un % mal formado: se usa tal cual (solo es la clave de una etiqueta)
    }

    return [
      { label: "Accesos", href: "/accesos" },
      { label: labels[`user:${userId}`] || "Configurar usuario" },
    ];
  }

  if (pathname === "/organizations/new") {
    return [{ label: "Organizaciones", href: "/" }, { label: "Nueva organización" }];
  }

  if (!orgId) {
    return [];
  }

  const orgBase = `/organizations/${orgId}`;
  const crumbs: Crumb[] = [
    { label: "Organizaciones", href: "/" },
    { label: organizationNames[orgId] || "Organización", href: orgBase },
  ];

  if (catalogId) {
    const catalogBase = `${orgBase}/catalogs/${catalogId}`;
    const [section, second, third] = afterCatalog;

    crumbs.push({ label: labels[`catalog:${catalogId}`] || "Catálogo", href: catalogBase });

    if (section === "fields") {
      crumbs.push({ label: "Campos", href: `${catalogBase}/fields` });

      if (second === "new") {
        crumbs.push({ label: "Nuevo campo" });
      } else if (second && third === "edit") {
        crumbs.push({ label: "Editar campo" });
      }
    } else if (section === "import") {
      crumbs.push({ label: "Importar" });
    } else if (section === "new") {
      crumbs.push({ label: "Nuevo registro" });
    } else if (section === "records") {
      crumbs.push({ label: "Editar registro" });
    }
  } else if (afterOrg[0] === "catalogs" && afterOrg[1] === "new") {
    crumbs.push({ label: "Nuevo catálogo" });
  } else if (afterOrg[0] === "catalogs" && afterOrg[1] === "inactive") {
    crumbs.push({ label: "Catálogos inactivos" });
  } else if (afterOrg[0] === "objective-plans") {
    crumbs.push({ label: "Objetivos", href: `${orgBase}?tab=objectives` }, { label: afterOrg[1] === "new" ? "Nuevo plan" : "Plan" });
  } else if (afterOrg[0] && ORG_PAGES[afterOrg[0]]) {
    crumbs.push({ label: ORG_PAGES[afterOrg[0]] });
  }

  return crumbs;
}

// Una sola miga no orienta (es la propia página): el AI DS pide migas solo desde el segundo nivel. Se normaliza aquí para que ningún consumidor las dibuje de más.
export function visibleBreadcrumbs(crumbs: Crumb[]): Crumb[] {
  return crumbs.length >= 2 ? crumbs : [];
}

// Nivel anterior real de la jerarquía (para «← Nivel anterior» en móvil): la miga inmediata anterior a la página actual; si esa no tuviera enlace, la más cercana que sí lo tenga.
export function parentCrumb(crumbs: Crumb[]): (Crumb & { href: string }) | null {
  for (let index = crumbs.length - 2; index >= 0; index -= 1) {
    const crumb = crumbs[index];

    if (crumb.href) {
      return { label: crumb.label, href: crumb.href };
    }
  }

  return null;
}
