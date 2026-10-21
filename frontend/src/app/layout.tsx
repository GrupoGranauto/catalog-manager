import type { Metadata } from "next";
import { Maven_Pro } from "next/font/google";
import "./globals.css";

import { AuthProvider } from "@/context/AuthContext";
import RequireAuth from "@/components/RequireAuth";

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

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="es" className={`${mavenPro.variable} h-full antialiased`}>
      <body className="min-h-full flex flex-col">
        <AuthProvider>
          <RequireAuth>{children}</RequireAuth>
        </AuthProvider>
      </body>
    </html>
  );
}
