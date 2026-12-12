import { chatPermitido, erro, falha, telegramBruto } from "../../../_central";

export const dynamic = "force-dynamic";

/**
 * GET /api/central/chats/:id/perfil[?de=remetente]&v=fotoId — foto de perfil do chat ou, com
 * `de`, de quem falou nesse chat. `v` muda quando a pessoa troca a foto: cache longo sem ficar velha.
 */
export async function GET(req: Request, ctx: { params: Promise<{ id: string }> }) {
  const auth = await chatPermitido(ctx.params);
  if ("erro" in auth) return auth.erro;
  const de = new URL(req.url).searchParams.get("de");
  if (de !== null && !/^-?\d+$/.test(de)) return erro(400, "remetente inválido");
  try {
    const res = await telegramBruto(`/photos/${de ?? auth.chatId}`, { prazoMs: 30_000 });
    return new Response(res.body, {
      headers: { "content-type": "image/jpeg", "cache-control": "private, max-age=2592000, immutable" },
    });
  } catch (e) {
    // Sem foto (ou não deu para baixar): a bolinha com as iniciais continua.
    if (String(e).includes(" 404:")) return erro(404, "sem foto");
    return falha(e);
  }
}
