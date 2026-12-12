import { createHmac, timingSafeEqual } from "node:crypto";

/** Mensagem de texto recebida, já reduzida ao que as rotinas usam. */
export type MensagemRecebida = { id: string; chatId: string; texto: string; nome: string };

/** OpenWA assina o corpo cru com HMAC-SHA256: header `X-OpenWA-Signature: sha256=<hex>`. */
export function assinaturaValida(corpo: string, header: string | null, segredo: string | undefined): boolean {
  if (!segredo || !header?.startsWith("sha256=")) return false;
  const esperado = createHmac("sha256", segredo).update(corpo).digest();
  const recebido = Buffer.from(header.slice(7), "hex");
  return recebido.length === esperado.length && timingSafeEqual(recebido, esperado);
}

/**
 * Só `message.received` de texto, que não seja nossa, de conversa individual ou
 * grupo (status/canal/broadcast ficam de fora). Qualquer outra coisa → null.
 */
export function extrairMensagem(payload: unknown): MensagemRecebida | null {
  const p = payload as { event?: string; data?: Record<string, unknown> } | null;
  const d = p?.data;
  if (p?.event !== "message.received" || !d || d.fromMe === true) return null;
  if (d.kind && d.kind !== "individual" && d.kind !== "group") return null;
  const texto = typeof d.body === "string" ? d.body.trim() : "";
  const id = typeof d.id === "string" ? d.id : "";
  const chatId = typeof d.chatId === "string" ? d.chatId : typeof d.from === "string" ? d.from : "";
  if (d.type !== "text" || !texto || !id || !chatId) return null;
  const contato = (d.contact ?? {}) as { name?: string; pushName?: string };
  return { id, chatId, texto, nome: contato.name || contato.pushName || String(d.author ?? d.from ?? chatId) };
}

export const SEM_RESPOSTA = "SEM_RESPOSTA";

/** Regras fixas + as da conversa. A IA só rascunha: um humano aprova antes de sair. */
export function montarSistema(conversa: { nome: string; tipo: string; instrucoes: string | null }): string {
  return [
    "Você escreve rascunhos de resposta de WhatsApp para a LF Viagens, agência de viagens que emite passagens com milhas.",
    `Conversa: ${conversa.nome} (${conversa.tipo}).`,
    "Português do Brasil, tom cordial e direto, mensagens curtas, sem markdown.",
    "Nunca invente preço, prazo, saldo, status de voo ou dado de reserva: se não estiver nesta conversa, diga que vai verificar.",
    "Nunca peça nem repita senha, código de verificação ou número completo de cartão.",
    `Se a mensagem exigir decisão humana (pagamento, reclamação, negociação, assunto que você não entende) ou não pedir resposta, responda só ${SEM_RESPOSTA}.`,
    conversa.instrucoes ? `Regras desta conversa:\n${conversa.instrucoes}` : "",
  ]
    .filter(Boolean)
    .join("\n");
}
