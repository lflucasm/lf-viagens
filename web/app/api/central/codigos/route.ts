import { NextResponse } from "next/server";
import { autorizar, erro } from "../_central";
import { emailDe, extrairCodigo, type CodigoEmail, type EmailHub } from "@/lib/codigoEmail";

export const dynamic = "force-dynamic";

/**
 * GET /api/central/codigos?minutos=30 — códigos de login das cias que chegaram
 * no e-mail hub, do mais novo pro mais velho. Lidos pelo Apps Script do hub
 * (scripts/apps-script/email-gol.gs, acao "codigos"); o popup da Central e o
 * emissor da extensão usam esta rota.
 */
export async function GET(req: Request) {
  const auth = await autorizar();
  if ("erro" in auth) return auth.erro;
  const url = process.env.EMAIL_GOL_URL;
  const token = process.env.EMAIL_GOL_TOKEN;
  if (!url || !token) return erro(503, "Leitor do e-mail hub não configurado (EMAIL_GOL_URL / EMAIL_GOL_TOKEN na Vercel)");
  const minutos = Math.min(240, Number(new URL(req.url).searchParams.get("minutos")) || 30);

  const res = await fetch(url, {
    method: "POST",
    body: JSON.stringify({ token, acao: "codigos", minutos }),
    cache: "no-store",
  }).catch(() => null);
  const corpo = (await res?.json().catch(() => null)) as { ok?: boolean; emails?: EmailHub[]; erro?: string } | null;
  if (!corpo?.ok || !Array.isArray(corpo.emails)) return erro(502, `O e-mail hub não respondeu${corpo?.erro ? `: ${corpo.erro}` : ""}`);

  const codigos = corpo.emails
    .map(extrairCodigo)
    .filter((c): c is CodigoEmail => c !== null)
    .sort((a, b) => b.data.localeCompare(a.data));
  // Sem "Olá FULANO" no e-mail (Smiles), o nome vem do cedente dono do Gmail que encaminhou ao hub.
  // shortcut: lê todos os cedentes com e-mail (17 em 12/2026); filtrar no banco se passar de alguns mil.
  if (codigos.some((c) => !c.nome && c.para)) {
    const { data } = await auth.supabase.from("cedentes").select("email_criado, nome_completo").not("email_criado", "is", null);
    const dono = new Map((data ?? []).map((d) => [(d.email_criado ?? "").trim().toLowerCase(), d.nome_completo]));
    for (const c of codigos) c.nome ??= dono.get(emailDe(c.para) ?? "") ?? null;
  }
  // lidos: quantos e-mails o hub achou — 0 é a busca do Apps Script, >0 sem código é o extrator.
  return NextResponse.json({ codigos, lidos: corpo.emails.length });
}
