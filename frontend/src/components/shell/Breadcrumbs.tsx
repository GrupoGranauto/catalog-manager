"use client";

import { ChevronRight } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";

import { parseShellPath } from "@/components/shell/routes";
import { useShell } from "@/components/shell/ShellContext";

interface Crumb {
  label: string;
  href?: string;
}

const ORG_PAGES: Record<string, string> = {
  edit: "Configuración",
  roles: "Roles y usuarios",
  audit: "Auditoría",
};

export default function Breadcrumbs() {
  const pathname = usePathname();
  const { organizationNames, labels } = useShell();

  const { orgId, catalogId, afterOrg, afterCatalog } = parseShellPath(pathname);

  const crumbs: Crumb[] = [];

  if (pathname === "/") {
    crumbs.push({ label: "Inicio" });
  } else if (pathname === "/deletion-requests") {
    crumbs.push(
      { label: "Inicio", href: "/" },
      { label: "Solicitudes de borrado" }
    );
  } else if (pathname === "/accesos") {
    crumbs.push({ label: "Accesos" });
  } else if (pathname.startsWith("/accesos/")) {
    let userId = pathname.split("/")[2] ?? "";

    try {
      userId = decodeURIComponent(userId);
    } catch {
      // una URL con un % mal formado: se usa tal cual (solo es la clave de una etiqueta)
    }

    crumbs.push(
      { label: "Accesos", href: "/accesos" },
      { label: labels[`user:${userId}`] || "Configurar usuario" }
    );
  } else if (pathname === "/organizations/new") {
    crumbs.push(
      { label: "Organizaciones", href: "/" },
      { label: "Nueva organización" }
    );
  } else if (orgId) {
    const orgBase = `/organizations/${orgId}`;

    crumbs.push(
      { label: "Organizaciones", href: "/" },
      { label: organizationNames[orgId] || "Organización", href: orgBase }
    );

    if (catalogId) {
      const catalogBase = `${orgBase}/catalogs/${catalogId}`;
      const [section, second, third] = afterCatalog;

      crumbs.push({
        label: labels[`catalog:${catalogId}`] || "Catálogo",
        href: catalogBase,
      });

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
    } else if (afterOrg[0] && ORG_PAGES[afterOrg[0]]) {
      crumbs.push({ label: ORG_PAGES[afterOrg[0]] });
    }
  }

  if (crumbs.length === 0) {
    return null;
  }

  return (
    <nav aria-label="Ruta de navegación" className="min-w-0">
      <ol className="flex min-w-0 items-center gap-1.5 text-sm">
        {crumbs.map((crumb, index) => {
          const isLast = index === crumbs.length - 1;

          return (
            <li key={index} className="flex min-w-0 items-center gap-1.5">
              {index > 0 && (
                <ChevronRight
                  className="h-3.5 w-3.5 shrink-0 text-muted/60"
                  aria-hidden="true"
                />
              )}

              {crumb.href && !isLast ? (
                <Link
                  href={crumb.href}
                  className="max-w-[10rem] truncate text-muted hover:text-primary sm:max-w-[14rem]"
                >
                  {crumb.label}
                </Link>
              ) : (
                <span
                  className="max-w-[12rem] truncate font-medium text-ink sm:max-w-[18rem]"
                  aria-current={isLast ? "page" : undefined}
                >
                  {crumb.label}
                </span>
              )}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
