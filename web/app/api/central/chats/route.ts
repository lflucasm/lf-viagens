import { NextResponse } from "next/server";
import { autorizar, falha, telegram, type ChatCentral } from "../_central";

export const dynamic = "force-dynamic";

/** GET /api/central/chats — chats do Telegram que quem pede pode ver (canais nunca). */
export async function GET() {
  const auth = await autorizar();
  if ("erro" in auth) return auth.erro;
  try {
    // shortcut: só os 200 chats mais recentes (teto do felip-ai); conversa mais antiga exige busca no TDLib.
    const chats = await telegram<ChatCentral[]>("/chats?limit=200");
    return NextResponse.json({
      admin: auth.admin,
      chats: chats
        .filter((c) => c.kind !== "channel" && auth.podeVer(c.id))
        .map((c) => ({ ...c, liberado: c.kind === "private" ? !auth.ocultos.has(c.id) : auth.liberados.has(c.id) })),
    });
  } catch (e) {
    return falha(e);
  }
}
