import { exigirColaboradorPorToken } from "../_auth";
import { acertarPassageiros, camposQueFaltam, datasDeNascimento } from "../_demanda";
import { extrairDemanda } from "../_lerDemanda";
import { lerDocumentosDasFotos, pareceDocumento } from "../_openai";

// Leitura de print por visão é lenta — o padrão de 10s do Vercel derruba a
// função antes de o modelo responder.
export const maxDuration = 60;

export async function POST(req: Request) {
  const { erro } = await exigirColaboradorPorToken(req);
  if (erro) return erro;

  const { images, texts } = await req.json().catch(() => ({ images: null, texts: null }));
  const imagens: string[] = Array.isArray(images) ? images.filter((i) => typeof i === "string" && i) : [];
  const textos: string[] = Array.isArray(texts) ? texts.filter((t) => typeof t === "string" && t.trim()) : [];
  if (!imagens.length && !textos.length) {
    return Response.json({ error: "Mande ao menos 1 imagem ('images') ou texto ('texts') da demanda" }, { status: 400 });
  }

  // Sem data de nascimento no texto, os passageiros só vêm nos documentos das
  // fotos: lê junto com o print (em paralelo) pra contar adultos/crianças/bebês
  // antes da busca. A extensão guarda e reaproveita no preenchimento.
  const datasDoTexto = datasDeNascimento(textos);
  const lerFotos = !datasDoTexto.length && imagens.length > 0;

  const [demandaLida, dasFotos] = await Promise.all([
    extrairDemanda(imagens, textos),
    lerFotos ? lerDocumentosDasFotos(imagens).catch(() => null) : null,
  ]);
  if (!demandaLida) return Response.json({ error: "IA não retornou resultado" }, { status: 502 });

  const passageirosDasFotos = dasFotos ? dasFotos.passageiros.filter(pareceDocumento) : null;
  const datas = datasDoTexto.length ? datasDoTexto : (passageirosDasFotos ?? []).map((p) => String(p.data_nascimento));
  const demanda = acertarPassageiros(demandaLida, datas);
  return Response.json({ demanda, faltam: camposQueFaltam(demanda), passageirosDasFotos, avisosDasFotos: dasFotos?.avisos ?? [] });
}
