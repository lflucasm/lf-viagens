import { NextResponse } from "next/server";
import { autorizar, erro, falha, felip } from "../_central";

export const dynamic = "force-dynamic";

type EstadoBot = { active: boolean; source: string; overrideExpiresAt: string | null };

/** GET /api/central/bot — o bot está respondendo agora? */
export async function GET() {
  const auth = await autorizar();
  if ("erro" in auth) return auth.erro;
  try {
    return NextResponse.json(await felip<EstadoBot>("/bot"));
  } catch (e) {
    return falha(e);
  }
}

/** PUT /api/central/bot { ativo } — liga/desliga as respostas (o Telegram segue conectado). */
export async function PUT(req: Request) {
  const auth = await autorizar();
  if ("erro" in auth) return auth.erro;
  const corpo = (await req.json().catch(() => null)) as { ativo?: unknown } | null;
  if (typeof corpo?.ativo !== "boolean") return erro(400, "ativo deve ser booleano");
  try {
    return NextResponse.json(await felip<EstadoBot>("/bot", { method: "PUT", body: { active: corpo.ativo } }));
  } catch (e) {
    return falha(e);
  }
}
