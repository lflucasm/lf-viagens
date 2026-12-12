import { NextResponse } from "next/server";
import { chatPermitido, erro, falha, idDaMensagem, idDoChat, telegram } from "../../../../_central";

export const dynamic = "force-dynamic";

type Ctx = { params: Promise<{ id: string; msg: string }> };

async function alvo(ctx: Ctx) {
  const auth = await chatPermitido(ctx.params);
  if ("erro" in auth) return { erro: auth.erro } as const;
  const msg = await idDaMensagem(ctx.params);
  if (msg === null) return { erro: erro(400, "mensagem inválida") } as const;
  return { ...auth, caminho: `/chats/${auth.chatId}/messages/${msg}` } as const;
}

/** PATCH /api/central/chats/:id/mensagens/:msg { texto } — edita uma mensagem nossa. */
export async function PATCH(req: Request, ctx: Ctx) {
  const a = await alvo(ctx);
  if ("erro" in a) return a.erro;
  const corpo = (await req.json().catch(() => null)) as { texto?: unknown } | null;
  const texto = typeof corpo?.texto === "string" ? corpo.texto.trim() : "";
  if (!texto || texto.length > 4096) return erro(400, "mensagem vazia ou longa demais");
  try {
    await telegram(a.caminho, { method: "PATCH", body: { text: texto } });
    return NextResponse.json({ ok: true });
  } catch (e) {
    return falha(e);
  }
}

/** DELETE /api/central/chats/:id/mensagens/:msg — apaga para todo mundo. */
export async function DELETE(_req: Request, ctx: Ctx) {
  const a = await alvo(ctx);
  if ("erro" in a) return a.erro;
  try {
    await telegram(a.caminho, { method: "DELETE" });
    return NextResponse.json({ ok: true });
  } catch (e) {
    return falha(e);
  }
}

/**
 * POST /api/central/chats/:id/mensagens/:msg — ações do menu da mensagem:
 * { acao: "reagir", emoji: string | null } · { acao: "fixar" | "desafixar" } · { acao: "encaminhar", para: chatId }
 */
export async function POST(req: Request, ctx: Ctx) {
  const a = await alvo(ctx);
  if ("erro" in a) return a.erro;
  const corpo = (await req.json().catch(() => null)) as { acao?: unknown; emoji?: unknown; para?: unknown } | null;
  try {
    switch (corpo?.acao) {
      case "reagir": {
        const emoji = corpo.emoji === null ? null : typeof corpo.emoji === "string" ? corpo.emoji : undefined;
        if (emoji === undefined) return erro(400, "emoji inválido");
        await telegram(`${a.caminho}/reaction`, { method: "POST", body: { emoji } });
        break;
      }
      case "fixar":
      case "desafixar":
        await telegram(`${a.caminho}/pin`, { method: "POST", body: { unpin: corpo.acao === "desafixar" } });
        break;
      case "encaminhar": {
        const para = idDoChat(String(corpo.para ?? ""));
        // O destino também precisa estar liberado para quem encaminha.
        if (para === null || !a.podeVer(para)) return erro(403, "chat de destino não liberado");
        await telegram(`${a.caminho}/forward`, { method: "POST", body: { to: para } });
        break;
      }
      default:
        return erro(400, "ação desconhecida");
    }
    return NextResponse.json({ ok: true });
  } catch (e) {
    return falha(e);
  }
}
