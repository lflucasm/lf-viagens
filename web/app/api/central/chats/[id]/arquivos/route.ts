import { NextResponse } from "next/server";
import { chatPermitido, erro, falha, telegram } from "../../../_central";

export const dynamic = "force-dynamic";
export const maxDuration = 180;

/** POST /api/central/chats/:id/arquivos { dataUrl, nome, legenda? } — foto ou arquivo do computador (clipe ou Ctrl+V). */
export async function POST(req: Request, ctx: { params: Promise<{ id: string }> }) {
  const auth = await chatPermitido(ctx.params);
  if ("erro" in auth) return auth.erro;
  const corpo = (await req.json().catch(() => null)) as { dataUrl?: unknown; nome?: unknown; legenda?: unknown } | null;
  const m = typeof corpo?.dataUrl === "string" ? corpo.dataUrl.match(/^data:([\w.+/-]*);base64,(.+)$/) : null;
  if (!m) return erro(400, "arquivo inválido");
  // ~10 MB: o mesmo teto do serviço do Telegram (base64 cresce 4/3).
  if (m[2].length > 14_000_000) return erro(413, "arquivo maior que 10 MB");
  try {
    await telegram(`/chats/${auth.chatId}/files`, {
      method: "POST",
      body: {
        base64: m[2],
        author: auth.nome,
        mime: m[1] || "application/octet-stream",
        name: typeof corpo?.nome === "string" ? corpo.nome.slice(0, 120) : "arquivo",
        caption: typeof corpo?.legenda === "string" ? corpo.legenda : "",
      },
      prazoMs: 170_000,
    });
    return NextResponse.json({ ok: true });
  } catch (e) {
    return falha(e);
  }
}
