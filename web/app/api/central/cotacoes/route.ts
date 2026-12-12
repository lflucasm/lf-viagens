import { NextResponse } from "next/server";
import { lerDemanda } from "@/lib/demandaChat";
import { autorizar, erro, falha, felip, telegram, type CotacaoBot } from "../_central";

export const dynamic = "force-dynamic";
// Procura nos grupos em comum com o comprador: duas buscas por grupo, passa dos 10 s padrão.
export const maxDuration = 30;

type Respondida = { chatId: number; chatTitle: string | null; messageId: number; text: string; at: string; reply: string };

/**
 * GET /api/central/cotacoes?remetente=ID — últimas demandas dessa pessoa nos grupos que
 * respondemos: as cotações do bot (felip-ai) e as respostas da equipe (telegram-central).
 */
export async function GET(req: Request) {
  const auth = await autorizar();
  if ("erro" in auth) return auth.erro;
  const remetente = new URL(req.url).searchParams.get("remetente") ?? "";
  // Só usuário (id positivo) que quem pede pode ver: é o privado dele que está aberto.
  if (!/^\d+$/.test(remetente) || !auth.podeVer(Number(remetente))) return erro(400, "remetente inválido");
  const [bot, grupos] = await Promise.allSettled([
    felip<CotacaoBot[]>(`/quotes?senderId=${remetente}&limit=5`),
    telegram<Respondida[]>(`/users/${remetente}/demands`, { prazoMs: 25_000 }),
  ]);
  if (bot.status === "rejected" && grupos.status === "rejected") return falha(bot.reason);
  if (grupos.status === "rejected") console.error("[central demandas]", grupos.reason);
  const doBot = bot.status === "fulfilled" ? bot.value.map((c) => ({ ...c, origem: "bot" as const })) : [];
  const daEquipe: CotacaoBot[] = (grupos.status === "fulfilled" ? grupos.value : [])
    .filter((r) => auth.podeVer(r.chatId))
    // A resposta do bot também sai da nossa conta: o mesmo pedido fica só como cotação do bot.
    .filter((r) => !doBot.some((c) => c.chatId === r.chatId && c.text.trim() === r.text.trim()))
    // Só pedido que cita o programa (LATAM, Smiles, GOL): resposta a conversa solta não é demanda.
    .flatMap((r) => {
      const d = lerDemanda(r.text);
      if (!d) return [];
      return {
        chatId: r.chatId,
        chatTitle: r.chatTitle,
        messageId: r.messageId,
        text: r.text,
        program: d.programa ?? null,
        quantity: d.milhas ?? null,
        cpfCount: d.cpfs ?? null,
        acceptedPrice: null,
        calculatedPrice: null,
        responseType: null,
        at: r.at,
        origem: "equipe" as const,
        reply: r.reply,
      };
    });
  const todas = [...doBot, ...daEquipe].sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
  return NextResponse.json(todas.slice(0, 5));
}
