import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // La imagen de producción (frontend/Dockerfile) compila con
  // NEXT_OUTPUT=standalone. En local no se define, así que `next dev`,
  // `next build` y `next start` siguen funcionando igual.
  output: process.env.NEXT_OUTPUT === "standalone" ? "standalone" : undefined,
};

export default nextConfig;
