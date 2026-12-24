import type { Metadata } from "next";
import { Maven_Pro } from "next/font/google";
import { headers } from "next/headers";
import "./globals.css";

import { AuthProvider } from "@/context/AuthContext";
import RequireAuth from "@/components/RequireAuth";
import SignOutNotice from "@/components/SignOutNotice";
import { THEME_BOOTSTRAP_SCRIPT } from "@/lib/theme";

const mavenPro = Maven_Pro({
  variable: "--font-maven",
  subsets: ["latin"],
});

// A-14: la CSP lleva un nonce distinto por peticion (src/proxy.ts), y Next solo puede
// aplicarlo al renderizar bajo demanda. Casi toda la app ya era dinamica (depende de la sesion);
// esto cubre tambien las pocas paginas que se prerenderizaban (login, 404, alta de organizacion).
export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Catalog Manager",
  description:
    "Gestión centralizada de catálogos · Auto Insights by Grupo Gran Auto",
};

export default async function RootLayout({ children }: LayoutProps<"/">) {
  // El script de arranque del tema es inline: necesita el nonce de la CSP de esta petición (src/proxy.ts).
  const nonce = (await headers()).get("x-nonce") ?? undefined;

  return (
    // suppressHydrationWarning: el script de arranque fija data-theme en <html> antes de hidratar (tema guardado en este navegador; claro por defecto).
    <html
      lang="es"
      data-theme="light"
      suppressHydrationWarning
      className={`${mavenPro.variable} h-full antialiased`}
    >
      <head>
        <script
          nonce={nonce}
          dangerouslySetInnerHTML={{ __html: THEME_BOOTSTRAP_SCRIPT }}
        />
      </head>

      <body className="min-h-full flex flex-col">
        <AuthProvider>
          <RequireAuth>{children}</RequireAuth>
          <SignOutNotice />
        </AuthProvider>
      </body>
    </html>
  );
}
