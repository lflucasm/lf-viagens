import { NextResponse } from "next/server";
import { chatPermitido, erro, falha, telegram } from "../../../_central";

export const dynamic = "force-dynamic";

/** POST /api/central/chats/:id/lido { lido } — marca o chat como lido ou não lido no Telegram. */
export async function POST(req: Request, ctx: { params: Promise<{ id: string }> }) {
  const auth = await chatPermitido(ctx.params);
  if ("erro" in auth) return auth.erro;
  const corpo = (await req.json().catch(() => null)) as { lido?: unknown } | null;
  if (typeof corpo?.lido !== "boolean") return erro(400, "lido deve ser booleano");
  try {
    await telegram(`/chats/${auth.chatId}/${corpo.lido ? "read" : "unread"}`, { method: "POST", body: {} });
    return NextResponse.json({ ok: true });
  } catch (e) {
    return falha(e);
  }
}
