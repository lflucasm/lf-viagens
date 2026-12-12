import {
  acertarPassageiros,
  datasDeNascimento,
} from "../../../../extensao/_demanda";
import { extrairDemanda } from "../../../../extensao/_lerDemanda";
import { chatPermitido, erro, falha, telegramBruto } from "../../../_central";

export const dynamic = "force-dynamic";
// Leitura de print por visão passa fácil dos 10s padrão.
export const maxDuration = 60;

const PROGRAMA: Record<string, string> = {
  latam: "LATAM Pass",
  smiles: "Smiles",
};

/**
 * POST /api/central/chats/:id/demanda — lê o print (e o texto) que o demandante
 * mandou no privado e devolve o que o painel de Emissão precisa para sugerir a conta.
 * Corpo: { fotos: id das mensagens com imagem (até 3), textos: string[] }.
 */
export async function POST(
  req: Request,
  ctx: { params: Promise<{ id: string }> },
) {
  const auth = await chatPermitido(ctx.params);
  if ("erro" in auth) return auth.erro;
  const corpo = await req.json().catch(() => ({}));
  const fotos: number[] = (Array.isArray(corpo.fotos) ? corpo.fotos : [])
    .filter(Number.isInteger)
    .slice(-3);
  const textos: string[] = (Array.isArray(corpo.textos) ? corpo.textos : [])
    .filter((t: unknown): t is string => typeof t === "string" && !!t.trim())
    .slice(-10);
  if (!fotos.length && !textos.length)
    return erro(400, "Nenhum print nem texto do demandante neste chat.");

  let imagens: string[];
  try {
    imagens = await Promise.all(
      fotos.map(async (id) => {
        const res = await telegramBruto(
          `/chats/${auth.chatId}/messages/${id}/file`,
          { prazoMs: 60_000 },
        );
        const tipo = res.headers.get("content-type") ?? "image/jpeg";
        return `data:${tipo};base64,${Buffer.from(await res.arrayBuffer()).toString("base64")}`;
      }),
    );
  } catch (e) {
    return falha(e);
  }

  const lida = await extrairDemanda(imagens, textos).catch(
    (e) => (console.error("[central demanda]", e), null),
  );
  if (!lida) return erro(502, "Não consegui ler o print agora. Tente de novo.");
  const d = acertarPassageiros(lida, datasDeNascimento(textos));
  const pagantes = Math.max(1, d.adultos + d.criancas);
  return Response.json({
    cia: d.cia,
    programa: PROGRAMA[d.cia] ?? null,
    // milhas do print são por passageiro; bebê de colo não entra na conta
    milhas: d.milhas ? d.milhas * pagantes : null,
    cpfs: Math.max(1, d.adultos + d.criancas + d.bebes),
    resumo: [
      d.origem && d.destino ? `${d.origem}→${d.destino}` : "",
      d.data,
      d.milhas ? `${d.milhas.toLocaleString("pt-BR")} mi × ${pagantes}` : "",
    ]
      .filter(Boolean)
      .join(" · "),
  });
}
