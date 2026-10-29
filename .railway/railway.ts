import { defineRailway, github, project, service } from "railway/iac";

// Catalog Manager (produccion). Linea base NEUTRAL: representa la configuracion viva de Railway tal como esta hoy, para adoptar IaC
// sin cambiar el comportamiento. Builder, healthchecks y politica de reinicio NO se declaran aqui (hoy no existen en Railway);
// se agregaran despues como una tarea de endurecimiento separada.
// Las variables NO se gestionan aqui (`variables.managed: false`): viven en Railway y este archivo nunca las lee ni las escribe.
export default defineRailway(() => {
  const catalogManagerWebProd = service("catalog-manager-web-prod", {
    source: github("GrupoGranauto/catalog-manager", { branch: "main", checkSuites: false, rootDirectory: "/frontend" }),
    replicas: { "us-east4-eqdc4a": 1 },
  });
  const catalogManagerApiProd = service("catalog-manager-api-prod", {
    source: github("GrupoGranauto/catalog-manager", { branch: "main", checkSuites: false, rootDirectory: "/backend" }),
    replicas: { "us-east4-eqdc4a": 1 },
  });

  return project("Catalog Manager", {
    variables: { managed: false },
    resources: [catalogManagerWebProd, catalogManagerApiProd],
  });
});
