import { defineRailway, github, project, service } from "railway/iac";

// Catalog Manager (produccion). Migrado desde backend/railway.json y frontend/railway.json (Config as Code, obsoleto en Railway).
// Las variables NO se gestionan aqui (`variables.managed: false`): viven en Railway y este archivo nunca las lee ni las escribe.
export default defineRailway(() => {
  const catalogManagerWebProd = service("catalog-manager-web-prod", {
    source: github("GrupoGranauto/catalog-manager", { branch: "main", checkSuites: false, rootDirectory: "/frontend" }),
    build: { buildEnvironment: "V3", builder: "DOCKERFILE", dockerfilePath: "Dockerfile" },
    deploy: { restartPolicyType: "ON_FAILURE", restartPolicyMaxRetries: 5 },
    healthcheck: "/login",
    healthcheckTimeout: 120,
    replicas: { "us-east4-eqdc4a": 1 },
  });
  const catalogManagerApiProd = service("catalog-manager-api-prod", {
    source: github("GrupoGranauto/catalog-manager", { branch: "main", checkSuites: false, rootDirectory: "/backend" }),
    build: { buildEnvironment: "V3", builder: "DOCKERFILE", dockerfilePath: "Dockerfile" },
    deploy: { restartPolicyType: "ON_FAILURE", restartPolicyMaxRetries: 5 },
    healthcheck: "/health",
    healthcheckTimeout: 60,
    replicas: { "us-east4-eqdc4a": 1 },
  });

  return project("Catalog Manager", {
    variables: { managed: false },
    resources: [catalogManagerWebProd, catalogManagerApiProd],
  });
});
