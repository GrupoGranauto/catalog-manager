import Badge from "@/components/ui/Badge";
import { MSG_VIGENCIA_IMMUTABLE, VIGENCIA_MODE_LABELS, vigenciaModeOf } from "@/lib/catalogVigencia";

// Modo de vigencia como INFORMACION (no es un control: se elige al crear el catalogo y no cambia). Solo se dibuja para catalogos historicos; un catalogo actual no muestra nada nuevo.
export default function VigenciaBadge({ catalog }: { catalog: { modo_vigencia?: string | null } | null | undefined }) {
  const mode = vigenciaModeOf(catalog);

  if (mode !== "historico") {
    return null;
  }

  return (
    <span tabIndex={0} data-tooltip={MSG_VIGENCIA_IMMUTABLE} data-vigencia-mode={mode} className="inline-flex rounded-full align-middle">
      <Badge tone="info">
        <span className="sr-only">Vigencia del catálogo: </span>
        {VIGENCIA_MODE_LABELS[mode]}
        <span className="sr-only">. {MSG_VIGENCIA_IMMUTABLE}</span>
      </Badge>
    </span>
  );
}
