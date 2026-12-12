import { NextResponse } from "next/server";
import { autorizar, erro, idDoChat } from "../_central";

/**
 * POST /api/central/grupos { chatId, titulo, liberado } — admin decide o que a equipe vê.
 * Grupo (id negativo) começa fechado e é liberado; privado (positivo) começa aberto e é escondido.
 */
export async function POST(req: Request) {
  const auth = await autorizar();
  if ("erro" in auth) return auth.erro;
  if (!auth.admin) return erro(403, "só admin");
  const corpo = (await req.json().catch(() => null)) as { chatId?: unknown; titulo?: unknown; liberado?: unknown } | null;
  const chatId = idDoChat(String(corpo?.chatId ?? ""));
  if (chatId === null || chatId === 0 || typeof corpo?.liberado !== "boolean") {
    return erro(400, "chatId e liberado são obrigatórios");
  }
  let error;
  if (chatId > 0) {
    const tabela = auth.supabase.from("central_privados_ocultos");
    ({ error } = corpo.liberado
      ? await tabela.delete().eq("chat_id", chatId)
      : await tabela.upsert({ chat_id: chatId, ocultado_por: auth.user.id }));
  } else {
    const tabela = auth.supabase.from("central_grupos_liberados");
    ({ error } = corpo.liberado
      ? await tabela.upsert({ chat_id: chatId, titulo: String(corpo.titulo ?? chatId).slice(0, 200), liberado_por: auth.user.id })
      : await tabela.delete().eq("chat_id", chatId));
  }
  if (error) return erro(500, error.message);
  return NextResponse.json({ ok: true });
}
