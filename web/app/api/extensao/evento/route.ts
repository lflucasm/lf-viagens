import { exigirColaboradorPorToken } from "../_auth";
import { validarEvento } from "./_evento";

// Painel do dono fica no backend da versão clientes; lá a equipe LF é espelhada pelo e-mail.
const PAINEL_URL = "https://extensao-google-chrome-clientes.vercel.app/api/admin/evento-lf";

/**
 * POST /api/extensao/evento  body: { tipo, cia?, quantidade? }
 *
 * A extensão avisa quando uma função sem IA termina (preenchimento, pagamento,
 * emissor, facial). Repassa para o painel da versão clientes, que conta isso à
 * parte dos usos da IA. Sem EVENTO_LF_SECRET configurado (mesmo valor nos dois backends), só ignora.
 */
export async function POST(req: Request) {
  const { erro, email } = await exigirColaboradorPorToken(req);
  if (erro) return erro;

  const evento = validarEvento(await req.json().catch(() => null));
  if (!evento) return Response.json({ error: "evento inválido" }, { status: 400 });

  const segredo = process.env.EVENTO_LF_SECRET;
  if (!segredo || !email) return Response.json({ ok: false, motivo: "registro desligado" });

  try {
    const res = await fetch(PAINEL_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json", "x-evento-secret": segredo },
      body: JSON.stringify({ email, ...evento }),
      signal: AbortSignal.timeout(8000),
    });
    if (!res.ok) console.error("[evento] painel respondeu", res.status);
    return Response.json({ ok: res.ok });
  } catch (e) {
    console.error("[evento] painel fora:", (e as Error).message);
    return Response.json({ ok: false });
  }
}
