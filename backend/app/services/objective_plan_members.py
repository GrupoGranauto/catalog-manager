"""CAT-OBJETIVOS (F29/F31): llaves vigentes de las dimensiones, leidas con el nucleo de CAT-LOOKUP.

No hay mecanismo propio: la dimension se trata como un campo REFERENCIA virtual y se usan la misma revalidacion del origen (`reference_read._resolve`: organizacion, proyecto, allowlist,
region, llave declarada y presentacion) y la misma consulta de opciones (`options_sql`: llaves unicas y vigentes). Falla cerrada: con CAT-LOOKUP apagado, un origen que no cumple, sin
llaves o con mas de las que se pueden verificar, no hay lista parcial.
"""

from google.cloud import bigquery

from app.services import objective_plan as op
from app.services import reference_read
from app.services.bq_policy import OP_REFERENCE_OPTIONS, build_job_config
from app.services.catalog_service import catalog_service
from app.services.reference_key_service import reference_key_service

PAGE_SIZE = 500
MAX_MEMBERS = 5000


def _unavailable() -> op.PlanError:
    return op.PlanError("PLAN_DIMENSIONS_UNAVAILABLE", "No se pudieron leer las llaves vigentes de las dimensiones.", 409)


class CatalogLookupProvider:
    """Proveedor real. En local se sustituyen sus lecturas; no abre nada mientras CAT-LOOKUP siga apagado."""

    def available(self) -> bool:
        return reference_read.enabled()

    def contract(self, dimension: op.Dimension) -> dict:
        """Contrato `referencia` v1 de la dimension: origen, llave declarada y presentacion."""
        return self._contract(dimension, self._declared(dimension))

    def _declared(self, dimension: op.Dimension) -> list[dict]:
        fields = {item["campo_id"]: item for item in reference_key_service._fields(dimension.catalog_id)}

        return [item for item in fields.values() if item.get("activo") is True and item.get("clave_referencia") is True]

    def _contract(self, dimension: op.Dimension, declared: list[dict]) -> dict:

        if len(declared) != 1 or not dimension.label_field_id:
            raise _unavailable()

        return {"v": 1, "catalogo_id": dimension.catalog_id, "campo_llave_id": declared[0]["campo_id"], "campo_presentacion_id": dimension.label_field_id}

    def options(self, dimension: op.Dimension, organization_id: str) -> list[tuple[str, str]]:
        """(llave, presentacion) de todas las llaves vigentes; sin presentacion se muestra la llave."""
        organization = catalog_service.get_organization(organization_id)
        declared = self._declared(dimension)

        if organization is None:
            raise _unavailable()

        contract = self._contract(dimension, declared)
        field = {"campo_id": dimension.key, "nombre_campo": dimension.key, "tipo": declared[0]["tipo"], "referencia": contract}
        # Destino virtual: la configuracion de datos de la organizacion, con la que CAT-LOOKUP decide proyecto, allowlist y region del origen.
        destination = {"organizacion_id": organization_id, "proyecto_bigquery": organization["proyecto_bigquery"], "dataset_bigquery": organization["dataset_catalogos"]}
        spec = reference_read._resolve(destination, field)
        found: list[tuple[str, str]] = []
        after: tuple[str, str] | None = None

        while True:
            parameters = [bigquery.ScalarQueryParameter("page_limit", "INT64", PAGE_SIZE)]

            if after:
                parameters += [bigquery.ScalarQueryParameter("after_label", "STRING", after[0]), bigquery.ScalarQueryParameter("after_key", "STRING", after[1])]

            rows = [dict(row.items()) for row in catalog_service._run_data_query(
                reference_read.options_sql(spec, search=False, after=after is not None),
                build_job_config(OP_REFERENCE_OPTIONS, query_parameters=parameters, catalog_id=dimension.catalog_id),
            )]
            found += [(str(row["llave_texto"]), str(row["llave_texto"] if row["presentacion"] is None else row["presentacion"])) for row in rows]

            if len(rows) < PAGE_SIZE:
                return found

            if len(found) >= MAX_MEMBERS:
                raise _unavailable()          # no se puede verificar la lista completa

            after = (rows[-1]["orden"], rows[-1]["llave_texto"])


class Members:
    """Lo que consume el servicio. `provider=None` (sin proveedor valido) tambien falla cerrado."""

    def __init__(self, provider):
        self.provider = provider

    def __call__(self, dimension: op.Dimension, organization_id: str) -> frozenset:
        return frozenset(key for key, _ in self.options(dimension, organization_id))

    def contract(self, dimension: op.Dimension) -> dict:
        if self.provider is None:
            raise _unavailable()

        try:
            return self.provider.contract(dimension)
        except op.PlanError:
            raise
        except Exception:          # noqa: BLE001 - mismo criterio que las opciones
            raise _unavailable() from None

    def options(self, dimension: op.Dimension, organization_id: str) -> list[tuple[str, str]]:
        """Lista completa en el orden del catalogo, o nada."""

        if self.provider is None:
            raise _unavailable()

        try:
            found = self.provider.options(dimension, organization_id) if self.provider.available() else []
        except op.PlanError:
            raise
        except Exception:          # noqa: BLE001 - el origen no cumple o no se pudo leer: nunca se sigue con una lista incompleta
            raise _unavailable() from None

        if not found or len(found) > MAX_MEMBERS:
            raise _unavailable()

        return found


lookup_members = Members(CatalogLookupProvider())
