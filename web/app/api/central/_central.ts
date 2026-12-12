import { NextResponse } from "next/server";
import { createClient } from "@/lib/supabase/server";
import { podeVerChat } from "@/lib/centralAcesso";

// Fase de teste: só o master usa a Central. Para liberar à equipe, mude para
// false — vale para as rotas daqui e para a página (app/(painel)/central).
export const CENTRAL_SO_ADMIN = true;

export type ChatCentral = {
  id: number;
  title: string;
  kind: "private" | "group" | "channel";
  unread: number;
  pinned: boolean;
  /** Marcado à mão como "não lido" (a bolinha sem número do Telegram). */
  unreadMark: boolean;
  /** Id da foto de perfil (versão para o cache), ou null se não tem foto. */
  photo: string | null;
  lastMessage: MensagemCentral | null;
};

export type MensagemCentral = {
  id: number;
  date: number;
  outgoing: boolean;
  senderId: number | null;
  replyTo: number | null;
  kind: string;
  /** Texto sem a assinatura do atendente (que vem em `author`). */
  text: string;
  /** Atendente que assinou esta mensagem nossa ("Nome:" em negrito no Telegram). */
  author: string | null;
  senderName: string | null;
  /** Foto de perfil de quem mandou (grupo), como `photo` do chat. */
  senderPhoto: string | null;
  file: { mime: string; name: string | null } | null;
  reactions: { emoji: string; count: number; mine: boolean }[];
  edited: boolean;
  /** Nossa e já lida pelo outro lado (os dois tiques). */
  read: boolean;
};

/** Cotação que o bot respondeu a alguém nos grupos (felip-ai, message_decision_logs). */
export type CotacaoBot = {
  chatId: number;
  chatTitle: string | null;
  messageId: number | null;
  text: string;
  program: string | null;
  quantity: number | null;
  cpfCount: number | null;
  acceptedPrice: number | null;
  calculatedPrice: number | null;
  responseType: string | null;
  at: string;
  /** Quem respondeu no grupo; "equipe" traz a nossa resposta em `reply`. */
  origem?: "bot" | "equipe";
  reply?: string;
};

/** Oferta de compra nossa ("COMPRO SMILES 48.8K 1 CPF 16"), juntando os balcões onde foi postada. */
export type OfertaCompra = {
  text: string;
  /** Nosso preço por milheiro, lido do fim da oferta. */
  price: number | null;
  at: string;
  posts: { chatId: number; chatTitle: string | null; messageId: number; at: string }[];
  /** Da mais barata à mais cara; sem preço no fim. Uma por vendedor (a mais nova). */
  replies: RespostaOferta[];
};

export type RespostaOferta = {
  chatId: number;
  chatTitle: string | null;
  messageId: number;
  offerId: number;
  senderId: number;
  senderName: string | null;
  senderPhoto: string | null;
  text: string;
  price: number | null;
  at: string;
  /** Respondemos essa resposta no grupo. */
  answered: boolean;
  /** Temos conversa no privado com o vendedor (já negociamos), com a data da última mensagem. */
  private: { lastAt: number | null } | null;
};

export const erro = (status: number, msg: string) => NextResponse.json({ erro: msg }, { status });

/** Colaborador ativo (e admin, enquanto CENTRAL_SO_ADMIN) + grupos liberados e privados escondidos. */
export async function autorizar() {
  const supabase = await createClient();
  const {
    data: { user },
  } = await supabase.auth.getUser();
  if (!user) return { erro: erro(401, "não autenticado") } as const;
  const [{ data: perfil }, { data: grupos }, ocultosRes] = await Promise.all([
    supabase.from("perfis").select("papel, ativo, nome").eq("id", user.id).maybeSingle(),
    supabase.from("central_grupos_liberados").select("chat_id"),
    supabase.from("central_privados_ocultos").select("chat_id"),
  ]);
  const admin = perfil?.papel === "admin";
  if (!perfil?.ativo || (CENTRAL_SO_ADMIN && !admin)) return { erro: erro(403, "sem acesso à Central") } as const;
  const liberados = new Set((grupos ?? []).map((g) => Number(g.chat_id)));
  const ocultos = new Set((ocultosRes.data ?? []).map((o) => Number(o.chat_id)));
  const acesso = { admin, liberados, ocultos: ocultosRes.error ? null : ocultos };
  const podeVer = (chatId: number) => podeVerChat(chatId, acesso);
  // Nome que assina as mensagens que essa pessoa manda pela Central.
  const nome: string = perfil.nome;
  return { supabase, user, admin, nome, liberados, ocultos, podeVer } as const;
}

type Pedido = { method?: string; body?: unknown; prazoMs?: number };

async function chamar(
  base: string | undefined,
  secret: string | undefined,
  nome: string,
  caminho: string,
  init?: Pedido,
) {
  if (!base || !secret) throw new Error(`${nome}: URL/segredo não configurados`);
  const res = await fetch(`${base}/internal/agency${caminho}`, {
    method: init?.method ?? "GET",
    headers: { "x-internal-secret": secret, "content-type": "application/json" },
    body: init?.body === undefined ? undefined : JSON.stringify(init.body),
    cache: "no-store",
    signal: AbortSignal.timeout(init?.prazoMs ?? 20_000),
  });
  if (!res.ok) throw new Error(`${nome} ${res.status}: ${(await res.text()).slice(0, 200)}`);
  return res;
}

/**
 * Telegram do proprietário: serviço próprio (telegram-central/, na VPS), não depende de PR no felip-ai.
 * Ids de mensagem são os do Telegram (os mesmos do Telegram Web). O segredo nunca vai ao navegador.
 */
export const telegramBruto = (caminho: string, init?: Pedido) =>
  chamar(
    process.env.TELEGRAM_CENTRAL_URL ?? "https://telegram.92-112-178-99.sslip.io",
    process.env.TELEGRAM_CENTRAL_SECRET,
    "telegram-central",
    caminho,
    init,
  );

export async function telegram<T>(caminho: string, init?: Pedido): Promise<T> {
  return (await telegramBruto(caminho, init)).json() as Promise<T>;
}

/** felip-ai: liga/desliga do bot de cotação e as cotações que ele respondeu. */
export async function felip<T>(caminho: string, init?: Pedido): Promise<T> {
  return (
    await chamar(process.env.FELIP_AI_URL, process.env.AGENCY_API_SECRET, "felip-ai", caminho, init)
  ).json() as Promise<T>;
}

export function falha(e: unknown) {
  console.error("[central]", e);
  return erro(502, "Telegram indisponível agora. Tente de novo em instantes.");
}

/** Id de mensagem vindo da URL (só dígitos). */
export async function idDaMensagem(params: Promise<{ msg: string }>) {
  const msg = (await params).msg;
  return /^\d+$/.test(msg) ? Number(msg) : null;
}

export function idDoChat(bruto: string): number | null {
  return /^-?\d+$/.test(bruto) ? Number(bruto) : null;
}

/** Autoriza e confere se quem pede pode ver este chat (id vindo da URL). */
export async function chatPermitido(params: Promise<{ id: string }>) {
  const auth = await autorizar();
  if ("erro" in auth) return { erro: auth.erro } as const;
  const chatId = idDoChat((await params).id);
  if (chatId === null || !auth.podeVer(chatId)) {
    return { erro: erro(403, "chat não liberado") } as const;
  }
  return { ...auth, chatId } as const;
}
