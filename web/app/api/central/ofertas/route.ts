import { NextResponse } from "next/server";
import { autorizar, falha, telegram, type OfertaCompra } from "../_central";

export const dynamic = "force-dynamic";
export const maxDuration = 60;

/**
 * GET /api/central/ofertas?desde=v — nossas ofertas de compra ("COMPRO …") nos balcões das últimas
 * 12 h, com as respostas de todos os grupos. Fica aberta até 25 s e volta assim que alguém responde.
 */
export async function GET(req: Request) {
  const auth = await autorizar();
  if ("erro" in auth) return auth.erro;
  const desde = new URL(req.url).searchParams.get("desde") ?? "-1";
  if (!/^-?\d+$/.test(desde)) return NextResponse.json({ erro: "desde inválido" }, { status: 400 });
  try {
    const r = await telegram<{ v: number; offers: OfertaCompra[] }>(`/offers?since=${desde}`, { prazoMs: 50_000 });
    // Só o que vem de grupo que essa pessoa pode ver.
    const offers = r.offers
      .map((o) => ({
        ...o,
        posts: o.posts.filter((p) => auth.podeVer(p.chatId)),
        replies: o.replies.filter((x) => auth.podeVer(x.chatId)),
      }))
      .filter((o) => o.posts.length > 0);
    return NextResponse.json({ v: r.v, offers });
  } catch (e) {
    return falha(e);
  }
}
