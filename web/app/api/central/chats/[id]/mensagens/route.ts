import { NextResponse } from "next/server";
import { chatPermitido, erro, falha, telegram, type MensagemCentral } from "../../../_central";

type Ctx = { params: Promise<{ id: string }> };

export const dynamic = "force-dynamic";

/** GET /api/central/chats/:id/mensagens[?q=][&limite=] — últimas mensagens (mais nova por último). */
export async function GET(req: Request, ctx: Ctx) {
  const auth = await chatPermitido(ctx.params);
  if ("erro" in auth) return auth.erro;
  const params = new URL(req.url).searchParams;
  // Padrão 50; até 100 para alcançar uma resposta de oferta mais antiga no grupo.
  const limite = Math.min(100, Math.max(1, Number(params.get("limite")) || 50));
  // ?q= busca dentro da conversa (a lupa), direto no Telegram.
  const q = (params.get("q") ?? "").trim().slice(0, 100);
  const busca = q ? `&q=${encodeURIComponent(q)}` : "";
  try {
    return NextResponse.json(await telegram<MensagemCentral[]>(`/chats/${auth.chatId}/messages?limit=${limite}${busca}`));
  } catch (e) {
    return falha(e);
  }
}

/** POST /api/central/chats/:id/mensagens { texto, responderA? } — envia pelo Telegram do proprietário. */
export async function POST(req: Request, ctx: Ctx) {
  const auth = await chatPermitido(ctx.params);
  if ("erro" in auth) return auth.erro;
  const corpo = (await req.json().catch(() => null)) as { texto?: unknown; responderA?: unknown } | null;
  const texto = typeof corpo?.texto === "string" ? corpo.texto.trim() : "";
  if (!texto || texto.length > 4096) return erro(400, "mensagem vazia ou longa demais");
  try {
    await telegram(`/chats/${auth.chatId}/messages`, {
      method: "POST",
      body: { text: texto, author: auth.nome, replyToMessageId: typeof corpo?.responderA === "number" ? corpo.responderA : undefined },
    });
    return NextResponse.json({ ok: true });
  } catch (e) {
    return falha(e);
  }
}
