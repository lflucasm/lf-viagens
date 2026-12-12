import { NextResponse } from "next/server";
import { chatPermitido, erro, falha, telegram } from "../../../_central";

export const dynamic = "force-dynamic";
export const maxDuration = 180;

/** POST /api/central/chats/:id/fotos { imagemDataUrl, legenda? } — print do emissor; volta quando a foto subiu. */
export async function POST(req: Request, ctx: { params: Promise<{ id: string }> }) {
  const auth = await chatPermitido(ctx.params);
  if ("erro" in auth) return auth.erro;
  const corpo = (await req.json().catch(() => null)) as { imagemDataUrl?: unknown; legenda?: unknown } | null;
  const m =
    typeof corpo?.imagemDataUrl === "string" ? corpo.imagemDataUrl.match(/^data:image\/[a-z]+;base64,(.+)$/) : null;
  if (!m) return erro(400, "imagemDataUrl inválida");
  try {
    await telegram(`/chats/${auth.chatId}/photos`, {
      method: "POST",
      body: { base64: m[1], author: auth.nome, caption: typeof corpo?.legenda === "string" ? corpo.legenda : "" },
      prazoMs: 170_000,
    });
    return NextResponse.json({ ok: true });
  } catch (e) {
    return falha(e);
  }
}
