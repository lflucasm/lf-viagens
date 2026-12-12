import { createClient } from "@supabase/supabase-js";

// Sem o generic Database de propósito: as tabelas whatsapp_* ainda não estão em
// lib/database.types.ts. shortcut: sem tipos nas linhas, regenerar os tipos e trocar quando a migração estiver aplicada.
export function dbWhatsapp() {
  return createClient(process.env.NEXT_PUBLIC_SUPABASE_URL!, process.env.SUPABASE_SERVICE_ROLE_KEY!, {
    auth: { autoRefreshToken: false, persistSession: false },
  });
}

async function telegram(metodo: string, corpo: Record<string, unknown>) {
  const r = await fetch(`https://api.telegram.org/bot${process.env.TELEGRAM_TOKEN}/${metodo}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(corpo),
  });
  if (!r.ok) console.error("telegram", metodo, r.status, await r.text());
}

export const telegramEnviar = (texto: string, botoes?: { texto: string; dado: string }[]) =>
  telegram("sendMessage", {
    chat_id: process.env.TELEGRAM_CHAT_ID,
    text: texto,
    reply_markup: botoes && { inline_keyboard: [botoes.map((b) => ({ text: b.texto, callback_data: b.dado })) ] },
  });

export const telegramResponderBotao = (id: string, texto: string) =>
  telegram("answerCallbackQuery", { callback_query_id: id, text: texto });

export const telegramTirarBotoes = (chatId: number, mensagemId: number, textoNovo: string) =>
  telegram("editMessageText", { chat_id: chatId, message_id: mensagemId, text: textoNovo });

/** Envia texto no WhatsApp pelo OpenWA. Lança erro se o gateway recusar. */
export async function openwaEnviarTexto(chatId: string, text: string) {
  const r = await fetch(`${process.env.OPENWA_URL}/api/sessions/${process.env.OPENWA_SESSION_ID}/messages/send-text`, {
    method: "POST",
    headers: { "content-type": "application/json", "x-api-key": process.env.OPENWA_API_KEY ?? "" },
    body: JSON.stringify({ chatId, text }),
  });
  if (!r.ok) throw new Error(`OpenWA ${r.status}: ${(await r.text()).slice(0, 200)}`);
}
