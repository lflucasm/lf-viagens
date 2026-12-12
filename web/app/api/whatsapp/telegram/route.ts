import { dbWhatsapp, openwaEnviarTexto, telegramResponderBotao, telegramTirarBotoes } from "../_io";

/**
 * POST /api/whatsapp/telegram — webhook do bot do Telegram (setWebhook com
 * secret_token). Trata só o clique em Enviar/Descartar de um rascunho.
 */
export async function POST(req: Request) {
  if (req.headers.get("x-telegram-bot-api-secret-token") !== process.env.TELEGRAM_WEBHOOK_SECRET) {
    return new Response("não autorizado", { status: 401 });
  }
  const cb = (await req.json()).callback_query as
    | { id: string; data?: string; message?: { message_id: number; text?: string; chat: { id: number } } }
    | undefined;
  if (!cb?.message || !cb.data) return Response.json({ ok: true });

  // Só o chat do proprietário aprova; qualquer outro chat que ache o bot não envia nada.
  if (String(cb.message.chat.id) !== process.env.TELEGRAM_CHAT_ID) return Response.json({ ok: true });

  const [acao, idTexto] = cb.data.split(":");
  const id = Number(idTexto);
  if ((acao !== "ok" && acao !== "no") || !Number.isInteger(id)) return Response.json({ ok: true });

  const db = dbWhatsapp();
  // Reserva o rascunho de forma atômica: clique duplo ou retry do Telegram não envia 2 vezes.
  const { data: r } = await db
    .from("whatsapp_rascunhos")
    .update({ status: acao === "ok" ? "enviando" : "descartado", decidido_em: new Date().toISOString() })
    .eq("id", id)
    .eq("status", "pendente")
    .select("chat_id,rascunho")
    .maybeSingle();
  if (!r) {
    await telegramResponderBotao(cb.id, "Esse rascunho já foi tratado.");
    return Response.json({ ok: true });
  }

  const texto = cb.message.text ?? "";
  if (acao === "no") {
    await telegramResponderBotao(cb.id, "Descartado.");
    await telegramTirarBotoes(cb.message.chat.id, cb.message.message_id, `${texto}\n\n🗑 Descartado`);
    return Response.json({ ok: true });
  }

  try {
    await openwaEnviarTexto(r.chat_id, r.rascunho);
    await db.from("whatsapp_rascunhos").update({ status: "enviado" }).eq("id", id);
    await db.from("whatsapp_mensagens").insert({ chat_id: r.chat_id, direcao: "enviada", texto: r.rascunho });
    await telegramResponderBotao(cb.id, "Enviado.");
    await telegramTirarBotoes(cb.message.chat.id, cb.message.message_id, `${texto}\n\n✅ Enviado`);
  } catch (e) {
    const erro = e instanceof Error ? e.message : String(e);
    await db.from("whatsapp_rascunhos").update({ status: "erro", erro }).eq("id", id);
    await telegramResponderBotao(cb.id, "Falhou, veja a mensagem.");
    await telegramTirarBotoes(cb.message.chat.id, cb.message.message_id, `${texto}\n\n⚠️ Não enviou: ${erro}`);
  }
  return Response.json({ ok: true });
}
