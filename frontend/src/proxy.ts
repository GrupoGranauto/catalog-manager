import { NextRequest, NextResponse } from "next/server";

import { AUTH_METHODS } from "@/lib/authMethods";
import { buildCsp } from "@/lib/csp";

// A-14: Content-Security-Policy con nonce por peticion (patron recomendado por Next.js para App
// Router). Next lee el nonce de esta cabecera y lo agrega a sus scripts y estilos; por eso las
// paginas se renderizan por peticion (ver `dynamic` en app/layout.tsx).
export function proxy(request: NextRequest) {
  const nonce = Buffer.from(crypto.randomUUID()).toString("base64");

  const csp = buildCsp({
    nonce,
    isDev: process.env.NODE_ENV === "development",
    apiUrl: process.env.NEXT_PUBLIC_API_URL,
    authDomain: process.env.NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN,
    phoneAuth: AUTH_METHODS.phone,
    authEmulatorUrl: process.env.NEXT_PUBLIC_FIREBASE_AUTH_EMULATOR_URL,
  });

  const requestHeaders = new Headers(request.headers);
  requestHeaders.set("x-nonce", nonce);
  requestHeaders.set("Content-Security-Policy", csp);

  const response = NextResponse.next({ request: { headers: requestHeaders } });
  response.headers.set("Content-Security-Policy", csp);

  return response;
}

export const config = {
  matcher: [
    {
      // Documentos HTML: no hace falta en estaticos ni en la API de sesion (JSON).
      source: "/((?!api|_next/static|_next/image|favicon.ico|brand/).*)",
      missing: [
        { type: "header", key: "next-router-prefetch" },
        { type: "header", key: "purpose", value: "prefetch" },
      ],
    },
  ],
};
