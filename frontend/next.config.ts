import type { NextConfig } from "next";

import { staticSecurityHeaders } from "./src/lib/csp";

const nextConfig: NextConfig = {
  // La imagen de producción (frontend/Dockerfile) compila con
  // NEXT_OUTPUT=standalone. En local no se define, así que `next dev`,
  // `next build` y `next start` siguen funcionando igual.
  output: process.env.NEXT_OUTPUT === "standalone" ? "standalone" : undefined,

  // A-14: cabeceras de seguridad fijas en todas las respuestas. La Content-Security-Policy
  // (lleva nonce) se pone en src/proxy.ts. Detalle: docs/headers-seguridad.md.
  async headers() {
    return [
      {
        source: "/(.*)",
        headers: staticSecurityHeaders({
          isProd: process.env.NODE_ENV === "production",
        }),
      },
    ];
  },
};

export default nextConfig;
