import Badge from "@/components/ui/Badge";
import { CATALOG_TYPE_LABELS, MSG_TYPE_IMMUTABLE, catalogTypeOf } from "@/lib/catalogType";

// Tipo del catalogo como INFORMACION (no es un control): el tipo se elige al crear el catalogo y no se puede cambiar, por eso no hay ningun selector ni accion aqui.
export default function CatalogTypeBadge({ catalog }: { catalog: { tipo_catalogo?: string | null } | null | undefined }) {
  const type = catalogTypeOf(catalog);

  return (
    <span tabIndex={0} data-tooltip={MSG_TYPE_IMMUTABLE} data-catalog-type={type} className="inline-flex rounded-full align-middle">
      <Badge tone={type === "objetivos" ? "info" : "neutral"}>
        <span className="sr-only">Tipo de catálogo: </span>
        {CATALOG_TYPE_LABELS[type]}
        <span className="sr-only">. {MSG_TYPE_IMMUTABLE}</span>
      </Badge>
    </span>
  );
}
