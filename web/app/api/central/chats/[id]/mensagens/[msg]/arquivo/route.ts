import { chatPermitido, erro, falha, telegramBruto } from "../../../../../_central";

export const dynamic = "force-dynamic";

/** GET /api/central/chats/:id/mensagens/:msg/arquivo — foto/documento da mensagem. */
export async function GET(_req: Request, ctx: { params: Promise<{ id: string; msg: string }> }) {
  const auth = await chatPermitido(ctx.params);
  if ("erro" in auth) return auth.erro;
  const msg = (await ctx.params).msg;
  if (!/^\d+$/.test(msg)) return erro(400, "mensagem inválida");
  try {
    const res = await telegramBruto(`/chats/${auth.chatId}/messages/${msg}/file`, { prazoMs: 60_000 });
    return new Response(res.body, {
      headers: {
        "content-type": res.headers.get("content-type") ?? "application/octet-stream",
        "cache-control": "private, max-age=86400",
      },
    });
  } catch (e) {
    return falha(e);
  }
}
