import { cookies } from "next/headers";
import { NextRequest, NextResponse } from "next/server";

import { isSameOriginRequest } from "@/lib/sameOrigin";

function crossSiteRejected() {
  return NextResponse.json({ error: "Origen no permitido" }, { status: 403 });
}

export async function POST(request: NextRequest) {
  if (!isSameOriginRequest(request.headers)) {
    return crossSiteRejected();
  }

  let token: unknown;
  try {
    ({ token } = await request.json());
  } catch {
    token = undefined;
  }

  if (!token || typeof token !== "string") {
    return NextResponse.json(
      { error: "Falta el token" },
      { status: 400 }
    );
  }

  const cookieStore = await cookies();

  cookieStore.set("session", token, {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production",
    path: "/",
    maxAge: 60 * 60,
  });

  return NextResponse.json({ status: "ok" });
}

export async function DELETE(request: NextRequest) {
  if (!isSameOriginRequest(request.headers)) {
    return crossSiteRejected();
  }

  const cookieStore = await cookies();

  cookieStore.delete("session");

  return NextResponse.json({ status: "ok" });
}
