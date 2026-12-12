import { NextResponse } from "next/server";
import { autorizar, falha, telegram } from "../_central";

export const dynamic = "force-dynamic";
export const maxDuration = 60;

/**
 * GET /api/central/novidades?desde=v — fica aberta até 25 s e volta assim que chega mensagem nova
 * no privado (o `v` muda). A Central então recarrega a lista e toca o aviso, mesmo com a aba escondida.
 */
export async function GET(req: Request) {
  const auth = await autorizar();
  if ("erro" in auth) return auth.erro;
  const desde = new URL(req.url).searchParams.get("desde") ?? "-1";
  if (!/^-?\d+$/.test(desde)) return NextResponse.json({ erro: "desde inválido" }, { status: 400 });
  try {
    return NextResponse.json(await telegram<{ v: number }>(`/updates?since=${desde}`, { prazoMs: 35_000 }));
  } catch (e) {
    return falha(e);
  }
}
