import Can from "@/components/Can";
import CatalogUnavailableView from "@/components/CatalogUnavailableView";
import ReactivateCatalogButton from "@/components/ReactivateCatalogButton";
import { BreadcrumbLabel } from "@/components/shell/ShellContext";

// Pantalla de una URL directa de catalogo que el backend no devuelve (ver lib/catalogAvailability.ts). La misma para la pagina del catalogo y todas sus subrutas.
//
// - Inactivo (el usuario puede ver la lista de inactivos de su organizacion): lo dice, con el nombre, y orienta al flujo ya existente: Reactivar solo para quien puede administrar el catalogo (el backend sigue
//   siendo la autoridad) y enlaces a "Catalogos inactivos" y a la organizacion. Tras reactivar, la propia pagina se vuelve a leer y abre el catalogo.
// - Cualquier otro caso (inexistente, de otra organizacion, sin acceso): un mensaje unico y generico. No hay forma de distinguir entre ellos desde aqui.
// Sin nombres de tabla, ids tecnicos ni detalles del servidor.
export default function CatalogUnavailable({
  organizationId,
  catalogId,
  inactiveName,
}: {
  organizationId: string;
  catalogId: string;
  // Solo cuando el catalogo esta inactivo y el usuario puede verlo.
  inactiveName?: string;
}) {
  return (
    <>
      {inactiveName !== undefined && <BreadcrumbLabel labelKey={`catalog:${catalogId}`} label={inactiveName} />}

      <CatalogUnavailableView
        organizationId={organizationId}
        inactiveName={inactiveName}
        reactivateAction={
          <Can organizationId={organizationId} capability="MANAGE_CATALOG">
            <ReactivateCatalogButton catalogId={catalogId} />
          </Can>
        }
      />
    </>
  );
}
