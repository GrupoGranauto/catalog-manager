import { defineRailway, github, project, service } from "railway/iac";

// Catalog Manager (produccion). Linea base IaC + healthcheck de despliegue (Railway solo consulta la ruta al iniciar un deployment, antes de
// enrutar trafico; no hay monitoreo continuo).
// El builder NO se declara: se probo `build.builder = "DOCKERFILE"` y Railway no lo persiste mediante IaC (el plan siguio proponiendo el mismo cambio).
// Cada servicio se construye con su Dockerfile, que Railway autodetecta en la raiz del directorio fuente.
// La politica de reinicio NO se declara: el valor por defecto de Railway ya es ON_FAILURE con 10 reintentos.
// Las variables NO se gestionan aqui (`variables.managed: false`): viven en Railway y este archivo nunca las lee ni las escribe.
export default defineRailway(() => {
  const catalogManagerWebProd = service("catalog-manager-web-prod", {
    source: github("GrupoGranauto/catalog-manager", { branch: "main", checkSuites: false, rootDirectory: "/frontend" }),
    healthcheck: "/login",
    healthcheckTimeout: 60,
    replicas: { "us-east4-eqdc4a": 1 },
  });
  const catalogManagerApiProd = service("catalog-manager-api-prod", {
    source: github("GrupoGranauto/catalog-manager", { branch: "main", checkSuites: false, rootDirectory: "/backend" }),
    healthcheck: "/health",
    healthcheckTimeout: 60,
    replicas: { "us-east4-eqdc4a": 1 },
  });

  return project("Catalog Manager", {
    variables: { managed: false },
    resources: [catalogManagerWebProd, catalogManagerApiProd],
  });
});
