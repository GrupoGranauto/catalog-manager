import Badge from "@/components/ui/Badge";
import { CATALOG_TYPE_LABELS, MSG_TYPE_IMMUTABLE, catalogTypeOf } from "@/lib/catalogType";

// Tipo del catalogo como INFORMACION (no es un control): el tipo se elige al crear el catalogo y no se puede cambiar, por eso no hay ningun selector ni accion aqui.
export default function CatalogTypeBadge({ catalog }: { catalog: { tipo_catalogo?: string | null } | null | undefined }) {
  const type = catalogTypeOf(catalog);

  return (
    <span title={MSG_TYPE_IMMUTABLE} data-catalog-type={type} className="inline-flex align-middle">
      <Badge tone={type === "objetivos" ? "info" : "neutral"}>
        <span className="sr-only">Tipo de catálogo: </span>
        {CATALOG_TYPE_LABELS[type]}
      </Badge>
    </span>
  );
}
