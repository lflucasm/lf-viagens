import { getOpenAI } from "../../extensao/_openai";
import { dbWhatsapp, telegramEnviar } from "../_io";
import { assinaturaValida, extrairMensagem, montarSistema, SEM_RESPOSTA } from "../_whatsapp";

export const maxDuration = 60;

const MODELO = process.env.LF_MODELO_WHATSAPP?.trim() || "gpt-6-luna";

/**
 * POST /api/whatsapp/webhook — o OpenWA chama aqui a cada mensagem recebida.
 *
 * Só age em conversa cadastrada em whatsapp_conversas (as dos clientes, que a
 * Luna atende no VollyChat, passam batido e nada delas é gravado). Gera um
 * rascunho com IA e manda pro Telegram com Enviar/Descartar; quem envia de
 * verdade é a rota ../telegram, depois do clique.
 */
export async function POST(req: Request) {
  const corpo = await req.text();
  if (!assinaturaValida(corpo, req.headers.get("x-openwa-signature"), process.env.OPENWA_WEBHOOK_SECRET)) {
    return new Response("assinatura inválida", { status: 401 });
  }

  const msg = extrairMensagem(JSON.parse(corpo));
  if (!msg) return Response.json({ ignorado: "não é texto recebido" });

  const db = dbWhatsapp();
  const { data: conversa, error: erroConversa } = await db.from("whatsapp_conversas").select("*").eq("chat_id", msg.chatId).eq("ativo", true).maybeSingle();
  // Erro de banco não é "conversa não cadastrada": 500 faz o OpenWA reenviar em vez de perder a mensagem em silêncio.
  if (erroConversa) return new Response(erroConversa.message, { status: 500 });
  if (!conversa) return Response.json({ ignorado: "conversa não cadastrada" });

  // msg_id é único: o OpenWA reenvia o webhook se demorarmos, e sem isto sairiam 2 rascunhos.
  const { error: dup } = await db.from("whatsapp_mensagens").insert({ msg_id: msg.id, chat_id: msg.chatId, direcao: "recebida", texto: msg.texto });
  if (dup?.code === "23505") return Response.json({ ignorado: "duplicada" });
  if (dup) return new Response(dup.message, { status: 500 });

  const { data: recentes } = await db.from("whatsapp_mensagens").select("direcao,texto").eq("chat_id", msg.chatId).order("em", { ascending: false }).limit(10);
  const historico = (recentes ?? []).reverse().map((m) => ({
    role: m.direcao === "recebida" ? ("user" as const) : ("assistant" as const),
    content: m.texto as string,
  }));

  const ia = await getOpenAI().chat.completions.create({
    model: MODELO,
    messages: [{ role: "system", content: montarSistema(conversa) }, ...historico],
  });
  const rascunho = ia.choices[0]?.message.content?.trim() ?? "";

  const cabecalho = `💬 ${conversa.nome} (${conversa.tipo})\n“${msg.texto}”`;
  if (!rascunho || rascunho.includes(SEM_RESPOSTA)) {
    await telegramEnviar(`${cabecalho}\n\n🤷 A IA preferiu não sugerir resposta. Responda você.`);
    return Response.json({ ok: true, rascunho: false });
  }

  const { data: linha, error } = await db.from("whatsapp_rascunhos").insert({ chat_id: msg.chatId, texto_recebido: msg.texto, rascunho }).select("id").single();
  if (error) return new Response(error.message, { status: 500 });

  await telegramEnviar(`${cabecalho}\n\n✍️ Sugestão:\n${rascunho}`, [
    { texto: "✅ Enviar", dado: `ok:${linha.id}` },
    { texto: "🗑 Descartar", dado: `no:${linha.id}` },
  ]);
  return Response.json({ ok: true, rascunho: true });
}
