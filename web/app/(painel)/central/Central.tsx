"use client";

import "./central.css";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { PainelEmissao, type DemandaPainel } from "./PainelEmissao";
import { Giro } from "@/components/BotaoEnviar";
import { ultimaDemanda } from "@/lib/demandaChat";
import { haQuanto, pedidoDaCotacao, programaDaCotacao, reais } from "@/lib/cotacaoBot";
import type { ContaEmissao } from "@/lib/sugestaoConta";
import type { ChatCentral, CotacaoBot, MensagemCentral, OfertaCompra, RespostaOferta } from "@/app/api/central/_central";

type Chat = ChatCentral & { liberado: boolean };
type EstadoBot = { active: boolean; source: string; overrideExpiresAt: string | null };
type Filtro = "todos" | "naolidos" | "private" | "group";
type Anexo = { dataUrl: string; nome: string; mime: string };

// shortcut: polling (chats 15s, conversa 5s, bot 10s), só com a aba visível; se ficar lento ou caro, trocar por SSE com os updates do Telegram.
const A_CADA_CHATS = 15_000;
const A_CADA_MSGS = 5_000;
// O bot é um só para a equipe inteira: quem liga/desliga muda a tela de todo mundo em até 10 s.
const A_CADA_BOT = 10_000;
const LIMITE_ARQUIVO = 10 * 1024 * 1024;

// Aba escondida não consulta: cada volta da lista são ~200 chamadas ao Telegram.
const aCada = (fn: () => unknown, ms: number) => setInterval(() => !document.hidden && fn(), ms);

// Aviso sonoro de mensagem nova no privado (lead), gerado na hora — sem arquivo de áudio.
// O navegador só deixa tocar depois que a pessoa clicou alguma vez na página.
let somCtx: AudioContext | undefined;
function tocarAviso() {
  try {
    const ctx = (somCtx ??= new AudioContext());
    void ctx.resume();
    const t = ctx.currentTime;
    [880, 1320].forEach((freq, i) => {
      const o = ctx.createOscillator();
      const g = ctx.createGain();
      const ini = t + i * 0.13;
      o.frequency.value = freq;
      g.gain.setValueAtTime(0.0001, ini);
      g.gain.exponentialRampToValueAtTime(0.3, ini + 0.01);
      g.gain.exponentialRampToValueAtTime(0.0001, ini + 0.35);
      o.connect(g).connect(ctx.destination);
      o.start(ini);
      o.stop(ini + 0.4);
    });
  } catch {
    // sem áudio no navegador: segue sem som
  }
}

/** Privados que receberam mensagem nova desde a volta anterior (vistos = último id por chat). */
function privadosComNovidade(chats: Chat[], vistos: Map<number, number> | null) {
  return chats.filter(
    (c) =>
      c.kind === "private" &&
      c.unread > 0 &&
      !!c.lastMessage &&
      !c.lastMessage.outgoing &&
      vistos !== null &&
      c.lastMessage.id > (vistos.get(c.id) ?? 0),
  );
}

const FUSO = "America/Sao_Paulo";
const hora = (s: number) => new Date(s * 1000).toLocaleTimeString("pt-BR", { timeZone: FUSO, hour: "2-digit", minute: "2-digit" });
const diaDe = (s: number) => new Date(s * 1000).toLocaleDateString("pt-BR", { timeZone: FUSO });
const hojeStr = () => new Date().toLocaleDateString("pt-BR", { timeZone: FUSO });

function quandoNaLista(s: number) {
  if (diaDe(s) === hojeStr()) return hora(s);
  const dias = (Date.now() / 1000 - s) / 86_400;
  if (dias < 6) return new Date(s * 1000).toLocaleDateString("pt-BR", { timeZone: FUSO, weekday: "short" }).replace(".", "");
  return new Date(s * 1000).toLocaleDateString("pt-BR", { timeZone: FUSO, day: "2-digit", month: "2-digit" });
}

function rotuloDoDia(s: number) {
  const d = diaDe(s);
  if (d === hojeStr()) return "Hoje";
  if (d === diaDe(Date.now() / 1000 - 86_400)) return "Ontem";
  return new Date(s * 1000).toLocaleDateString("pt-BR", { timeZone: FUSO, day: "numeric", month: "long" });
}

const CORES = ["#4b6a8f", "#a97c2f", "#5f7f6e", "#9a5b4a", "#34465b", "#6d5a8a", "#3f7a86"];
const corDe = (id: number) => CORES[Math.abs(id) % CORES.length];
const NOMES = ["#dab567", "#7fb3d5", "#8fd1a8", "#e59a8c", "#c3a6e8", "#7fd0d6"];
const corDoNome = (id: number | null) => NOMES[Math.abs(id ?? 0) % NOMES.length];
const iniciais = (t: string) =>
  t
    .replace(/[^\p{L}\p{N}\s]/gu, "")
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((p) => p[0].toUpperCase())
    .join("") || "?";

const ROTULO_MIDIA: Record<string, string> = {
  photo: "Foto",
  document: "Arquivo",
  voicenote: "Áudio",
  audio: "Áudio",
  video: "Vídeo",
  sticker: "Figurinha",
  animation: "GIF",
};

function textoDe(m: MensagemCentral) {
  const rotulo = m.kind === "text" ? "" : (ROTULO_MIDIA[m.kind] ?? m.kind);
  return [rotulo, m.text].filter(Boolean).join(" · ");
}

// URL vira link: http(s) ou www.; pontuação final (fim de frase) fica de fora do link.
const URL_RE = /(https?:\/\/[^\s<]+|www\.[^\s<]+)/g;
function comLinks(t: string) {
  return t.split(URL_RE).flatMap((p, i) => {
    if (i % 2 === 0) return p ? [p] : [];
    const url = p.replace(/[.,;:!?)\]"'»]+$/, "");
    return [
      <a
        key={i}
        href={url.startsWith("www.") ? `https://${url}` : url}
        target="_blank"
        rel="noreferrer"
        className="cn-link"
        onClick={(e) => e.stopPropagation()}
        onDoubleClick={(e) => e.stopPropagation()}
      >
        {url}
      </a>,
      p.slice(url.length),
    ];
  });
}

const autorDe = (m: MensagemCentral, chat: string) => (m.outgoing ? "Você" : (m.senderName ?? chat));
const naoLido = (c: Chat) => c.unread > 0 || c.unreadMark;

const REACOES = ["👍", "❤️", "🙏", "👀", "✅", "😂", "🔥"];
const EMOJIS = [..."😀😂😅😊😍😘😎🤔😴😢😭😡👍👎👏🙏💪🤝👀✅❌⚠️🔥🎉❤️💛💙✈️🛫🛬🧳🌎🏖️📌📎📷💰💳🕐📅🙌😉🤗"];

// Ícones desenhados no traço do Telegram (24px, stroke 1.6).
const ICONES = {
  busca: "M11 4.5a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13ZM16 16l4 4",
  pin: "M9 4h6l-1 6 3 3H7l3-3-1-6ZM12 13v7",
  ticks: "m3 13 4 4 8-9M11 16l1 1 8-9",
  tick: "m5 13 4 4 10-10",
  lido: "M4 7h16v10H4zM4 7l8 6 8-6M14 18l2 2 4-4",
  naolido: "M4 7h16v10H4zM4 7l8 6 8-6",
  painel: "M6 4.5h12A2.5 2.5 0 0 1 20.5 7v10a2.5 2.5 0 0 1-2.5 2.5H6A2.5 2.5 0 0 1 3.5 17V7A2.5 2.5 0 0 1 6 4.5ZM14.5 4.5v15",
  clipe: "m20 11.5-7.8 7.8a5 5 0 0 1-7-7L13 4.5a3.3 3.3 0 0 1 4.7 4.7L9.9 17a1.7 1.7 0 0 1-2.4-2.4l7.1-7.1",
  emoji: "M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17ZM8.5 14.5a4.5 4.5 0 0 0 7 0M9.3 10h.01M14.7 10h.01",
  enviar: "M4.5 12 20 4.5 15.5 20l-3.2-6.8L4.5 12ZM12.3 13.2 20 4.5",
  desce: "m6 9 6 6 6-6",
  responder: "M9.5 6 4 11.5 9.5 17M4.5 11.5H14a6 6 0 0 1 6 6v.5",
  copiar: "M10.5 8.5h7a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2h-7a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2ZM15.5 8.5v-2a2 2 0 0 0-2-2h-7a2 2 0 0 0-2 2v7a2 2 0 0 0 2 2h2",
  encaminhar: "M14.5 6 20 11.5 14.5 17M19.5 11.5H10a6 6 0 0 0-6 6v.5",
  editar: "M15 5.5 18.5 9 8.5 19H5v-3.5l10-10Z",
  apagar: "M5 7h14M10 7V5h4v2M7 7l1 12h8l1-12",
  aviao: "M21 15.5v-1.7l-7.5-4.6V4.5a1.5 1.5 0 0 0-3 0v4.7L3 13.8v1.7l7.5-2.3v4.6l-2 1.5V21l3.5-1 3.5 1v-1.7l-2-1.5v-4.6l7.5 2.3Z",
  fechar: "M6 6l12 12M18 6 6 18",
  mais: "M12 5.5h.01M12 12h.01M12 18.5h.01",
  voltar: "M14.5 6 8.5 12l6 6",
  arquivo: "M14 3.5H7a1.5 1.5 0 0 0-1.5 1.5v14A1.5 1.5 0 0 0 7 20.5h10a1.5 1.5 0 0 0 1.5-1.5V8L14 3.5ZM14 3.5V8h4.5",
} as const;
type NomeIcone = keyof typeof ICONES;

function Icone({ nome, className = "cn-i" }: { nome: NomeIcone; className?: string }) {
  const grosso = nome === "mais" || nome === "emoji";
  return (
    <svg viewBox="0 0 24 24" className={className} fill="none" aria-hidden="true">
      <path
        d={ICONES[nome]}
        stroke="currentColor"
        strokeWidth={grosso ? 2.2 : 1.6}
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

/** Bolinha do chat/pessoa: iniciais por baixo, foto do Telegram por cima quando tem (e carregou). */
function Avatar({ nome, cor, src, className = "cn-av" }: { nome: string; cor: string; src?: string; className?: string }) {
  const [falhou, setFalhou] = useState(false);
  return (
    <span className={className} style={{ background: cor }} aria-hidden="true">
      {iniciais(nome)}
      {src && !falhou && (
        // eslint-disable-next-line @next/next/no-img-element -- foto servida pela própria rota, com cache
        <img src={src} alt="" loading="lazy" decoding="async" onError={() => setFalhou(true)} />
      )}
    </span>
  );
}

const fotoDoChat = (c: Chat) => (c.photo ? `/api/central/chats/${c.id}/perfil?v=${c.photo}` : undefined);

async function api<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, { ...init, headers: { "content-type": "application/json" }, cache: "no-store" });
  const corpo = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(corpo.erro ?? `Erro ${res.status}`);
  return corpo as T;
}

const lerArquivo = (f: File) =>
  new Promise<Anexo>((ok, falhou) => {
    const r = new FileReader();
    r.onload = () => ok({ dataUrl: String(r.result), nome: f.name || "print.png", mime: f.type });
    r.onerror = () => falhou(r.error);
    r.readAsDataURL(f);
  });

export function Central({ contas, semSaldo, hoje }: { contas: ContaEmissao[]; semSaldo: number; hoje: string }) {
  const [chats, setChats] = useState<Chat[] | null>(null);
  const [admin, setAdmin] = useState(false);
  const [erroChats, setErroChats] = useState("");
  const [filtro, setFiltro] = useState<Filtro>("todos");
  const [busca, setBusca] = useState("");
  // O chat clicado fica guardado: se sair da lista (só vêm os 200 mais recentes), a conversa não fecha.
  const [clicado, setClicado] = useState<Chat | null>(null);
  const abertoId = clicado?.id ?? null;
  const [msgs, setMsgs] = useState<MensagemCentral[]>([]);
  const [erroMsgs, setErroMsgs] = useState("");
  const [texto, setTexto] = useState("");
  const [enviando, setEnviando] = useState(false);
  const [respondendo, setRespondendo] = useState<MensagemCentral | null>(null);
  const [editando, setEditando] = useState<MensagemCentral | null>(null);
  const [anexo, setAnexo] = useState<Anexo | null>(null);
  const [arrastando, setArrastando] = useState(false);
  const [paleta, setPaleta] = useState(false);
  const [menuMsg, setMenuMsg] = useState<{ m: MensagemCentral; x: number; y: number } | null>(null);
  const [menuChat, setMenuChat] = useState<{ c: Chat; x: number; y: number } | null>(null);
  const [encaminhando, setEncaminhando] = useState<MensagemCentral | null>(null);
  const [buscaEnc, setBuscaEnc] = useState("");
  const [buscaAberta, setBuscaAberta] = useState(false);
  const [termo, setTermo] = useState("");
  const [resultados, setResultados] = useState<MensagemCentral[] | null>(null);
  const [destaque, setDestaque] = useState<number | null>(null);
  const [noFim, setNoFim] = useState(true);
  const [vistoAte, setVistoAte] = useState(0);
  // null = automático: aberto em tela larga, fechado (gaveta) em tela estreita.
  const [painel, setPainel] = useState<boolean | null>(null);
  const [cotacoes, setCotacoes] = useState<{ chatId: number; lista: CotacaoBot[] } | null>(null);
  const [dispensadas, setDispensadas] = useState<Set<string>>(() => new Set());
  const [demandaEscolhida, setDemandaEscolhida] = useState<{ chatId: number; d: DemandaPainel } | null>(null);
  const [bot, setBot] = useState<EstadoBot | null>(null);
  const [erroBot, setErroBot] = useState("");
  const [aviso, setAviso] = useState("");
  const campoRef = useRef<HTMLTextAreaElement>(null);
  const arquivoRef = useRef<HTMLInputElement>(null);
  const listaRef = useRef<HTMLDivElement>(null);
  const encRef = useRef<HTMLDialogElement>(null);
  const noFimRef = useRef(true);
  const abertoRef = useRef<number | null>(null);
  // null até a primeira volta: o que já estava lá ao abrir a página não apita.
  const vistosRef = useRef<Map<number, number> | null>(null);

  const avisar = useCallback((t: string) => {
    setAviso(t);
    setTimeout(() => setAviso((a) => (a === t ? "" : a)), 2600);
  }, []);

  // Promessa com .then (e não async/await): o setState fica num callback, como o lint do React pede.
  const carregarChats = useCallback(
    () =>
      api<{ admin: boolean; chats: Chat[] }>("/api/central/chats").then(
        (r) => {
          // O privado aberto com a aba na frente já está sendo lido: não apita.
          const novos = privadosComNovidade(r.chats, vistosRef.current).filter(
            (c) => document.hidden || c.id !== abertoRef.current,
          );
          if (novos.length) tocarAviso();
          vistosRef.current = new Map(r.chats.map((c) => [c.id, c.lastMessage?.id ?? 0]));
          setChats(r.chats);
          setAdmin(r.admin);
          setErroChats("");
        },
        (e: Error) => setErroChats(e.message),
      ),
    [],
  );

  useEffect(() => {
    carregarChats();
    // Lista segue mesmo com a aba escondida, para o som do privado tocar enquanto se trabalha em
    // outra aba (o telegram-central guarda a lista 10 s em cache: várias abas não somam chamadas).
    const t = setInterval(carregarChats, A_CADA_CHATS);
    return () => clearInterval(t);
  }, [carregarChats]);

  // Tempo real: uma consulta fica aberta no servidor e volta assim que chega mensagem no privado.
  // É resposta de rede, não relógio: o Chrome não atrasa isso com a aba escondida.
  useEffect(() => {
    const parar = new AbortController();
    (async () => {
      let v = -1;
      while (!parar.signal.aborted) {
        try {
          const r = await api<{ v: number }>(`/api/central/novidades?desde=${v}`, { signal: parar.signal });
          if (v !== -1 && r.v !== v) carregarChats();
          v = r.v;
        } catch {
          if (parar.signal.aborted) return;
          await new Promise((ok) => setTimeout(ok, 5000)); // serviço fora: tenta de novo sem martelar
        }
      }
    })();
    return () => parar.abort();
  }, [carregarChats]);

  useEffect(() => {
    const ler = () =>
      api<EstadoBot>("/api/central/bot").then(
        (b) => {
          setBot(b);
          setErroBot("");
        },
        (e: Error) => setErroBot(e.message),
      );
    ler();
    const t = aCada(ler, A_CADA_BOT);
    return () => clearInterval(t);
  }, []);

  // Aberto por uma resposta de oferta: carrega mais mensagens para alcançar a resposta.
  const limiteMsgs = useRef(50);
  const carregarMsgs = useCallback(
    (id: number) =>
      api<MensagemCentral[]>(`/api/central/chats/${id}/mensagens?limite=${limiteMsgs.current}`).then(
        (r) => {
          // Resposta atrasada de um chat que já foi trocado não sobrescreve o atual.
          if (abertoRef.current === id) setMsgs(r);
          setErroMsgs("");
        },
        (e: Error) => setErroMsgs(e.message),
      ),
    [],
  );

  useEffect(() => {
    abertoRef.current = abertoId;
    if (abertoId === null) return;
    carregarMsgs(abertoId);
    const t = aCada(() => carregarMsgs(abertoId), A_CADA_MSGS);
    return () => clearInterval(t);
  }, [abertoId, carregarMsgs]);

  // Privado aberto: busca a cotação que o bot fez para essa pessoa nos grupos.
  const abertoPrivado = clicado?.kind === "private" ? clicado.id : null;
  useEffect(() => {
    if (abertoPrivado === null) return;
    api<CotacaoBot[]>(`/api/central/cotacoes?remetente=${abertoPrivado}`).then(
      (lista) => setCotacoes({ chatId: abertoPrivado, lista }),
      () => setCotacoes({ chatId: abertoPrivado, lista: [] }),
    );
  }, [abertoPrivado]);

  const ultimaId = msgs.at(-1)?.id;
  useEffect(() => {
    const lista = listaRef.current;
    // O scroll dispara o onScroll, que marca as novas como vistas.
    if (lista && noFimRef.current) lista.scrollTop = lista.scrollHeight;
  }, [ultimaId]);

  // Chat (grupo ou privado) aberto e rolado até a última mensagem = lido, como no Telegram. Só com
  // mensagem nova (unread > 0): a bolinha de "marcar como não lido" posta à mão fica até alguém tirar.
  const chatParaLer = clicado ? chats?.find((c) => c.id === clicado.id) : undefined;
  const unreadAberto = chatParaLer?.unread ?? 0;
  // Aba escondida não lê: o que chegou enquanto se estava em outra aba fica não lido até voltar.
  const [visivel, setVisivel] = useState(true);
  useEffect(() => {
    const ver = () => setVisivel(!document.hidden);
    ver();
    document.addEventListener("visibilitychange", ver);
    return () => document.removeEventListener("visibilitychange", ver);
  }, []);
  useEffect(() => {
    if (!chatParaLer || unreadAberto === 0 || !noFim || msgs.length === 0 || !visivel) return;
    marcarLido(chatParaLer, true, false);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- dispara pelo id/contagem, não pelo objeto do chat
  }, [chatParaLer?.id, unreadAberto, noFim, ultimaId, msgs.length, visivel]);

  // Ctrl+V em qualquer lugar da conversa: print/arquivo vira anexo, como no Telegram.
  useEffect(() => {
    if (abertoId === null) return;
    const colar = (e: ClipboardEvent) => {
      const f = e.clipboardData?.files?.[0];
      if (!f) return;
      e.preventDefault();
      anexar(f);
    };
    window.addEventListener("paste", colar);
    return () => window.removeEventListener("paste", colar);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- anexar só lê `editando`
  }, [abertoId, editando]);

  useEffect(() => {
    if (encaminhando) encRef.current?.showModal();
  }, [encaminhando]);

  const aberto = chats?.find((c) => c.id === abertoId) ?? clicado;
  const porId = useMemo(() => new Map(msgs.map((m) => [m.id, m])), [msgs]);
  const novas = msgs.filter((m) => !m.outgoing && m.id > vistoAte).length;
  const totalNaoLidos = (chats ?? []).filter(naoLido).length;

  const q = busca.trim().toLowerCase();
  const visiveis = (chats ?? []).filter(
    (c) =>
      (filtro === "todos" || (filtro === "naolidos" ? naoLido(c) : c.kind === filtro)) &&
      (!q || c.title.toLowerCase().includes(q)),
  );

  // Aviso de demanda: a cotação mais recente do bot para quem está no privado.
  const listaCot = cotacoes && cotacoes.chatId === abertoId ? cotacoes.lista : [];
  const cotacao = listaCot[0];
  const chaveCot = cotacao ? `${abertoId}:${cotacao.at}` : "";
  const mostrarDemanda = !!cotacao && !dispensadas.has(chaveCot) && !buscaAberta;
  // Fica dentro da conversa, em cima do último bloco de mensagens do cliente (o que aparece ao abrir o chat).
  const ancoraDemanda = useMemo(() => {
    let i = msgs.findLastIndex((m) => !m.outgoing);
    while (i > 0 && !msgs[i - 1].outgoing) i--;
    return msgs[i]?.id;
  }, [msgs]);
  const avisoDemanda = mostrarDemanda && cotacao && abertoId !== null && (
    <AvisoDemanda
      c={cotacao}
      antes={listaCot.slice(1, 3)}
      onDispensar={() => setDispensadas((s) => new Set(s).add(chaveCot))}
      onUsar={() => {
        setDemandaEscolhida({
          chatId: abertoId,
          d: {
            programa: programaDaCotacao(cotacao.program),
            milhas: cotacao.quantity ?? undefined,
            cpfs: cotacao.cpfCount ?? undefined,
          },
        });
        setPainel(true);
      }}
    />
  );

  const demandaChat =useMemo(() => ultimaDemanda(msgs), [msgs]);
  // Privado: só o último pedido do demandante — o bloco de mensagens dele que tem o último
  // print (até a nossa resposta anterior) e o que veio depois. Pedido antigo não entra na conta.
  const doDemandante = useMemo(() => {
    const ult = msgs.slice(-30);
    let ini = ult.findLastIndex((m) => !m.outgoing && m.file?.mime.startsWith("image/"));
    if (ini < 0) ini = ult.length;
    while (ini > 0 && !ult[ini - 1].outgoing) ini--;
    const deles = ult.slice(ini).filter((m) => !m.outgoing);
    return {
      fotos: deles.filter((m) => m.file?.mime.startsWith("image/")).map((m) => m.id),
      textos: deles.map((m) => m.text).filter(Boolean),
    };
  }, [msgs]);
  const [inicialPainel, origemPainel]: [DemandaPainel | undefined, string] =
    demandaEscolhida && demandaEscolhida.chatId === abertoId
      ? [demandaEscolhida.d, "da demanda no grupo"]
      : cotacao && programaDaCotacao(cotacao.program)
        ? [
            {
              programa: programaDaCotacao(cotacao.program),
              milhas: cotacao.quantity ?? undefined,
              cpfs: cotacao.cpfCount ?? undefined,
            },
            cotacao.origem === "equipe" ? "da demanda no grupo" : "da cotação do bot",
          ]
        : demandaChat
          ? [demandaChat, "lido do chat"]
          : [undefined, "preencha à mão"];

  function abrir(c: Chat) {
    setMenuChat(null);
    if (c.id === abertoId) return;
    setMsgs([]);
    setErroMsgs("");
    setRespondendo(null);
    setEditando(null);
    setAnexo(null);
    setTexto("");
    setBuscaAberta(false);
    setResultados(null);
    setVistoAte(0);
    setNoFim(true);
    noFimRef.current = true;
    limiteMsgs.current = 50;
    setClicado(c);
  }

  // Clique numa resposta de oferta: abre o grupo já na mensagem dela (ou o privado do vendedor).
  const irParaDepois = useRef<number | null>(null);
  function abrirDaOferta(alvo: { id: number; title: string; kind: "private" | "group" }, msgId?: number) {
    const c: Chat = chats?.find((x) => x.id === alvo.id) ?? {
      ...alvo,
      unread: 0,
      pinned: false,
      unreadMark: false,
      photo: null,
      lastMessage: null,
      liberado: false,
    };
    if (c.id === abertoId && (!msgId || porId.has(msgId))) {
      if (msgId) irPara(msgId);
      return;
    }
    if (c.id !== abertoId) abrir(c);
    irParaDepois.current = msgId ?? null;
    if (msgId) {
      limiteMsgs.current = 100;
      if (c.id === abertoId) carregarMsgs(c.id);
    }
  }
  useEffect(() => {
    const id = irParaDepois.current;
    if (id === null || porId.size === 0 || (!porId.has(id) && limiteMsgs.current < 100)) return;
    irParaDepois.current = null;
    if (porId.has(id)) requestAnimationFrame(() => irPara(id));
    else avisar("Essa resposta é mais antiga que as últimas 100 mensagens do grupo.");
  }, [porId, avisar]);

  function irPara(id: number) {
    document.getElementById(`msg-${id}`)?.scrollIntoView({ block: "center", behavior: "smooth" });
    setDestaque(id);
    setTimeout(() => setDestaque((d) => (d === id ? null : d)), 1600);
  }

  function irProFim() {
    const l = listaRef.current;
    if (l) l.scrollTo({ top: l.scrollHeight, behavior: "smooth" });
  }

  async function anexar(f: File) {
    if (f.size > LIMITE_ARQUIVO) {
      avisar("Arquivo maior que 10 MB: o Telegram da Central não envia.");
      return;
    }
    try {
      setAnexo(await lerArquivo(f));
      // Anexo sai como mensagem nova: o texto de uma edição em curso não vira legenda.
      if (editando) setTexto("");
      setEditando(null);
      campoRef.current?.focus();
    } catch {
      avisar("Não consegui ler esse arquivo.");
    }
  }

  function iniciarEdicao(m: MensagemCentral) {
    setMenuMsg(null);
    setEditando(m);
    setRespondendo(null);
    setAnexo(null);
    setTexto(m.text);
    campoRef.current?.focus();
  }

  function responderA(m: MensagemCentral) {
    setMenuMsg(null);
    setRespondendo(m);
    setEditando(null);
    campoRef.current?.focus();
  }

  async function marcarLido(c: Chat, lido: boolean, avisando = true) {
    setMenuChat(null);
    setChats((cs) => cs?.map((x) => (x.id === c.id ? { ...x, unread: lido ? 0 : x.unread, unreadMark: !lido } : x)) ?? cs);
    try {
      await api(`/api/central/chats/${c.id}/lido`, { method: "POST", body: JSON.stringify({ lido }) });
      if (avisando) avisar(lido ? "Marcado como lido" : "Marcado como não lido");
    } catch (e) {
      avisar((e as Error).message);
    }
    carregarChats();
  }

  async function enviar(e?: React.FormEvent) {
    e?.preventDefault();
    if (abertoId === null || enviando) return;
    const t = texto.trim();
    if (!t && !anexo) return;
    setEnviando(true);
    try {
      if (anexo) {
        await api(`/api/central/chats/${abertoId}/arquivos`, {
          method: "POST",
          body: JSON.stringify({ dataUrl: anexo.dataUrl, nome: anexo.nome, legenda: t }),
        });
      } else if (editando) {
        await api(`/api/central/chats/${abertoId}/mensagens/${editando.id}`, {
          method: "PATCH",
          body: JSON.stringify({ texto: t }),
        });
      } else {
        await api(`/api/central/chats/${abertoId}/mensagens`, {
          method: "POST",
          body: JSON.stringify({ texto: t, responderA: respondendo?.id }),
        });
      }
      setTexto("");
      setRespondendo(null);
      setEditando(null);
      setAnexo(null);
      noFimRef.current = true;
      // Responder lê a conversa, como no Telegram.
      if (aberto && naoLido(aberto)) marcarLido(aberto, true, false);
      await carregarMsgs(abertoId);
    } catch (err) {
      setErroMsgs((err as Error).message);
    } finally {
      setEnviando(false);
    }
  }

  async function acaoMsg(m: MensagemCentral, corpo: object, ok?: string) {
    if (abertoId === null) return;
    setMenuMsg(null);
    try {
      await api(`/api/central/chats/${abertoId}/mensagens/${m.id}`, { method: "POST", body: JSON.stringify(corpo) });
      if (ok) avisar(ok);
      await carregarMsgs(abertoId);
    } catch (e) {
      avisar((e as Error).message);
    }
  }

  function reagir(m: MensagemCentral, emoji: string) {
    const minha = m.reactions.find((r) => r.mine)?.emoji;
    acaoMsg(m, { acao: "reagir", emoji: minha === emoji ? null : emoji });
  }

  async function apagar(m: MensagemCentral) {
    setMenuMsg(null);
    if (abertoId === null || !window.confirm("Apagar esta mensagem para todos no Telegram?")) return;
    try {
      await api(`/api/central/chats/${abertoId}/mensagens/${m.id}`, { method: "DELETE" });
      avisar("Mensagem apagada");
      await carregarMsgs(abertoId);
    } catch (e) {
      avisar((e as Error).message);
    }
  }

  async function copiar(m: MensagemCentral) {
    setMenuMsg(null);
    try {
      if (m.file?.mime.startsWith("image/") && abertoId !== null) {
        // A área de transferência só aceita PNG: converte a foto antes de copiar.
        const blob = await (await fetch(`/api/central/chats/${abertoId}/mensagens/${m.id}/arquivo`)).blob();
        const bmp = await createImageBitmap(blob);
        const tela = document.createElement("canvas");
        tela.width = bmp.width;
        tela.height = bmp.height;
        tela.getContext("2d")?.drawImage(bmp, 0, 0);
        const png = await new Promise<Blob>((ok, falhou) => tela.toBlob((b) => (b ? ok(b) : falhou()), "image/png"));
        await navigator.clipboard.write([new ClipboardItem({ "image/png": png })]);
        avisar("Foto copiada");
      } else {
        await navigator.clipboard.writeText(m.text);
        avisar("Texto copiado");
      }
    } catch {
      avisar("O navegador não deixou copiar.");
    }
  }

  async function encaminharPara(destino: Chat) {
    const m = encaminhando;
    encRef.current?.close();
    if (!m) return;
    await acaoMsg(m, { acao: "encaminhar", para: destino.id }, `Encaminhada para ${destino.title}`);
  }

  async function buscarNaConversa(e: React.FormEvent) {
    e.preventDefault();
    if (abertoId === null || !termo.trim()) return;
    try {
      setResultados(
        await api<MensagemCentral[]>(`/api/central/chats/${abertoId}/mensagens?q=${encodeURIComponent(termo.trim())}`),
      );
    } catch (err) {
      avisar((err as Error).message);
    }
  }

  async function alternarBot() {
    if (!bot) return;
    setErroBot("");
    try {
      setBot(await api<EstadoBot>("/api/central/bot", { method: "PUT", body: JSON.stringify({ ativo: !bot.active }) }));
    } catch (e) {
      setErroBot((e as Error).message);
    }
  }

  async function alternarLiberado(c: Chat) {
    setMenuChat(null);
    try {
      await api("/api/central/grupos", {
        method: "POST",
        body: JSON.stringify({ chatId: c.id, titulo: c.title, liberado: !c.liberado }),
      });
      setChats((cs) => cs?.map((x) => (x.id === c.id ? { ...x, liberado: !c.liberado } : x)) ?? cs);
      avisar(
        c.kind === "group"
          ? c.liberado ? "Grupo fechado para a equipe" : "Grupo liberado para a equipe"
          : c.liberado ? "Conversa escondida da equipe" : "Conversa visível para a equipe",
      );
    } catch (e) {
      avisar((e as Error).message);
    }
  }

  function abrirMenuMsg(m: MensagemCentral, x: number, y: number) {
    setMenuMsg({ m, x: Math.min(x, window.innerWidth - 248), y: Math.min(y, window.innerHeight - 400) });
  }

  const placeholder = anexo ? "Legenda (opcional)" : editando ? "Editar mensagem" : "Escreva uma mensagem…";

  return (
    <div className={`cn ${painel === false ? "sem-painel" : painel ? "painel-on" : ""} ${aberto ? "com-chat" : ""}`}>
      {/* ── Chats ── */}
      <aside className="cn-lista" aria-label="Chats">
        <div className="cn-lista-topo">
          <label className="cn-campo-busca">
            <Icone nome="busca" />
            <input value={busca} onChange={(e) => setBusca(e.target.value)} placeholder="Buscar chat" aria-label="Buscar chat" />
          </label>
          <div className="cn-bot">
            <Icone nome="aviao" className="cn-i" />
            <div>
              <b>Bot de cotação</b>
              <span>
                {bot === null
                  ? erroBot || "Consultando…"
                  : erroBot || (bot.active ? "Respondendo nos grupos" : "Desligado: ninguém recebe resposta")}
              </span>
            </div>
            <button
              type="button"
              className="cn-switch"
              role="switch"
              aria-checked={!!bot?.active}
              aria-label="Bot de cotação ligado"
              disabled={!bot}
              onClick={alternarBot}
              title={bot?.overrideExpiresAt ? `Até ${hora(Date.parse(bot.overrideExpiresAt) / 1000)}, depois volta à agenda` : undefined}
            />
          </div>
        </div>
        <div className="cn-abas" role="tablist" aria-label="Filtrar chats">
          {(
            [
              ["todos", "Todos"],
              ["naolidos", "Não lidos"],
              ["private", "Privados"],
              ["group", "Grupos"],
            ] as const
          ).map(([v, r]) => (
            <button key={v} type="button" role="tab" aria-selected={filtro === v} onClick={() => setFiltro(v)}>
              {r}
              {v === "naolidos" && totalNaoLidos > 0 && <span className="cn-n">{totalNaoLidos}</span>}
            </button>
          ))}
        </div>
        <ul className="cn-chats">
          {chats === null && !erroChats && <li className="cn-aviso-lista">Carregando chats…</li>}
          {erroChats && <li className="cn-aviso-lista erro">{erroChats}</li>}
          {chats !== null && visiveis.length === 0 && (
            <li className="cn-aviso-lista">{filtro === "naolidos" ? "Tudo lido por aqui." : "Nenhum chat aqui."}</li>
          )}
          {visiveis.map((c) => {
            const u = c.lastMessage;
            return (
              <li key={c.id}>
                <button
                  type="button"
                  className="cn-chat"
                  aria-current={c.id === abertoId ? "true" : undefined}
                  onClick={() => abrir(c)}
                  onContextMenu={(e) => {
                    e.preventDefault();
                    setMenuChat({ c, x: Math.min(e.clientX, window.innerWidth - 248), y: Math.min(e.clientY, window.innerHeight - 160) });
                  }}
                >
                  <Avatar key={c.photo} nome={c.title} cor={corDe(c.id)} src={fotoDoChat(c)} />
                  <span className="cn-chat-nome">
                    {c.title}
                    {c.kind === "group" && <span className="cn-tag">GRUPO</span>}
                    {admin && c.kind === "private" && !c.liberado && <span className="cn-tag">SÓ VOCÊ</span>}
                  </span>
                  <span className="cn-chat-hora">
                    {u?.outgoing && <Icone nome={u.read ? "ticks" : "tick"} className="cn-ticks" />}
                    {u && quandoNaLista(u.date)}
                  </span>
                  <span className="cn-chat-prev">
                    {u ? (
                      <>
                        {u.outgoing && <b>Você: </b>}
                        {textoDe(u)}
                      </>
                    ) : (
                      " "
                    )}
                  </span>
                  <span className="cn-chat-fim">
                    {c.unread > 0 ? (
                      <span className="cn-badge" aria-label={`${c.unread} não lidas`}>
                        {c.unread}
                      </span>
                    ) : c.unreadMark ? (
                      <span className="cn-badge ponto" aria-label="Marcado como não lido" />
                    ) : (
                      c.pinned && <Icone nome="pin" className="cn-pin" />
                    )}
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      </aside>

      {/* ── Conversa ── */}
      {/* data-lf-central-*: a extensão (content-central.js) lê daqui qual chat está aberto. */}
      <section
        className="cn-conversa"
        data-lf-central-chat-id={aberto?.id ?? ""}
        data-lf-central-chat-nome={aberto?.title ?? ""}
        onDragOver={(e) => {
          if (!aberto || !e.dataTransfer.types.includes("Files")) return;
          e.preventDefault();
          setArrastando(true);
        }}
        onDragLeave={(e) => {
          if (!e.currentTarget.contains(e.relatedTarget as Node)) setArrastando(false);
        }}
        onDrop={(e) => {
          e.preventDefault();
          setArrastando(false);
          const f = e.dataTransfer.files[0];
          if (f && aberto) anexar(f);
        }}
      >
        {aberto ? (
          <>
            <header className="cn-topo">
              <button type="button" className="cn-ib cn-voltar" aria-label="Voltar para os chats" onClick={() => setClicado(null)}>
                <Icone nome="voltar" />
              </button>
              <Avatar key={`${aberto.id}:${aberto.photo}`} nome={aberto.title} cor={corDe(aberto.id)} src={fotoDoChat(aberto)} />
              <div className="cn-quem">
                <h1>{aberto.title}</h1>
                <span>
                  {aberto.kind === "group"
                    ? aberto.liberado ? "grupo · liberado para a equipe" : "grupo"
                    : aberto.liberado ? "conversa privada" : "conversa privada · escondida da equipe"}
                </span>
              </div>
              {admin && aberto.kind === "group" && (
                <button
                  type="button"
                  className="cn-pilula"
                  aria-pressed={aberto.liberado}
                  onClick={() => alternarLiberado(aberto)}
                  title="Liberar este grupo para a equipe ver na Central"
                >
                  {aberto.liberado ? "Liberado" : "Liberar para equipe"}
                </button>
              )}
              {admin && aberto.kind === "private" && (
                <button
                  type="button"
                  className="cn-pilula"
                  aria-pressed={!aberto.liberado}
                  onClick={() => alternarLiberado(aberto)}
                  title="Conversa escondida não aparece para a equipe na Central"
                >
                  {aberto.liberado ? "Esconder da equipe" : "Escondida da equipe"}
                </button>
              )}
              <button
                type="button"
                className="cn-ib"
                aria-pressed={buscaAberta}
                aria-label="Buscar na conversa"
                title="Buscar na conversa"
                onClick={() => {
                  setBuscaAberta((b) => !b);
                  setResultados(null);
                }}
              >
                <Icone nome="busca" />
              </button>
              <button
                type="button"
                className="cn-ib"
                aria-label={naoLido(aberto) ? "Marcar como lido" : "Marcar como não lido"}
                title={naoLido(aberto) ? "Marcar como lido" : "Marcar como não lido"}
                onClick={() => marcarLido(aberto, naoLido(aberto))}
              >
                <Icone nome={naoLido(aberto) ? "lido" : "naolido"} />
              </button>
              <span className="cn-sep" aria-hidden="true" />
              <button
                type="button"
                className="cn-ib"
                aria-pressed={painel !== false}
                aria-label="Painel de emissão"
                title="Painel de emissão"
                onClick={() => setPainel((p) => !(p ?? window.matchMedia("(min-width: 1181px)").matches))}
              >
                <Icone nome="painel" />
              </button>
            </header>

            {buscaAberta && (
              <form className="cn-busca-conversa" onSubmit={buscarNaConversa}>
                <label className="cn-campo-busca">
                  <Icone nome="busca" />
                  <input
                    autoFocus
                    value={termo}
                    onChange={(e) => setTermo(e.target.value)}
                    onKeyDown={(e) => e.key === "Escape" && setBuscaAberta(false)}
                    placeholder="Buscar nesta conversa (Enter)"
                    aria-label="Buscar nesta conversa"
                  />
                </label>
                <button type="button" className="cn-ib" aria-label="Fechar busca" onClick={() => setBuscaAberta(false)}>
                  <Icone nome="fechar" />
                </button>
              </form>
            )}

            {buscaAberta && resultados ? (
              <div className="cn-resultados">
                {resultados.length === 0 && <p className="cn-nota">Nada encontrado com “{termo}”.</p>}
                {resultados.map((m) => (
                  <button
                    key={m.id}
                    type="button"
                    className="cn-resultado"
                    onClick={() => {
                      if (porId.has(m.id)) {
                        setBuscaAberta(false);
                        setTimeout(() => irPara(m.id), 50);
                      } else avisar("Mensagem antiga: fora das últimas 50 carregadas.");
                    }}
                  >
                    <small>
                      {autorDe(m, aberto.title)} · {diaDe(m.date)} {hora(m.date)}
                    </small>
                    {textoDe(m) || "Mensagem"}
                  </button>
                ))}
              </div>
            ) : (
              <div
                ref={listaRef}
                className="cn-msgs"
                // Foto que termina de carregar empurra a conversa: quem estava no fim continua no fim.
                onLoadCapture={(e) => noFimRef.current && (e.currentTarget.scrollTop = e.currentTarget.scrollHeight)}
                onScroll={(e) => {
                  const l = e.currentTarget;
                  const fim = l.scrollHeight - l.scrollTop - l.clientHeight < 80;
                  noFimRef.current = fim;
                  setNoFim(fim);
                  if (fim && ultimaId) setVistoAte(ultimaId);
                }}
              >
                {msgs.length === 0 && !erroMsgs && <p className="cn-vazio">Carregando mensagens…</p>}
                {msgs.length > 0 && ancoraDemanda === undefined && avisoDemanda}
                {msgs.map((m, i) => {
                  const ant = msgs[i - 1];
                  const prox = msgs[i + 1];
                  const novoDia = !ant || diaDe(ant.date) !== diaDe(m.date);
                  const mesmo = (a?: MensagemCentral) =>
                    !!a && a.outgoing === m.outgoing && a.senderId === m.senderId && diaDe(a.date) === diaDe(m.date);
                  const original = m.replyTo ? porId.get(m.replyTo) : undefined;
                  const imagem = m.file?.mime.startsWith("image/");
                  // Foto, áudio e vídeo já aparecem como mídia: o rótulo ("Foto", "Áudio"…) não se repete no texto.
                  const midiaNoBalao = imagem || /^(audio|video)\//.test(m.file?.mime ?? "");
                  return (
                    <div key={m.id} style={{ display: "contents" }}>
                      {novoDia && <span className="cn-dia">{rotuloDoDia(m.date)}</span>}
                      {m.id === ancoraDemanda && avisoDemanda}
                      <div
                        id={`msg-${m.id}`}
                        className={`cn-linha ${m.outgoing ? "out" : "in"} ${mesmo(ant) && !novoDia ? "seq" : ""} ${
                          mesmo(prox) ? "" : "ult"
                        } ${destaque === m.id || respondendo?.id === m.id || editando?.id === m.id ? "destaque" : ""}`}
                        onContextMenu={(e) => {
                          if (window.getSelection()?.toString()) return; // texto selecionado: menu do navegador (copiar)
                          e.preventDefault();
                          abrirMenuMsg(m, e.clientX, e.clientY);
                        }}
                        onDoubleClick={() => responderA(m)}
                      >
                        {aberto.kind === "group" &&
                          !m.outgoing &&
                          (mesmo(prox) ? (
                            <span className="cn-av-m" aria-hidden="true" />
                          ) : (
                            <Avatar
                              key={`${m.senderId}:${m.senderPhoto}`}
                              nome={m.senderName ?? aberto.title}
                              cor={corDe(m.senderId ?? aberto.id)}
                              src={
                                m.senderPhoto
                                  ? `/api/central/chats/${aberto.id}/perfil?de=${m.senderId}&v=${m.senderPhoto}`
                                  : undefined
                              }
                              className="cn-av cn-av-m"
                            />
                          ))}
                        <div className={`cn-m ${m.outgoing ? "out" : "in"}`}>
                          {m.author && <span className="cn-autor">{m.author}:</span>}
                          {m.senderName && aberto.kind === "group" && !mesmo(ant) && (
                            <span className="cn-autor" style={{ color: corDoNome(m.senderId) }}>
                              {m.senderName}
                            </span>
                          )}
                          {m.replyTo && (
                            <button type="button" className="cn-cit" onClick={() => original && irPara(original.id)} disabled={!original}>
                              <b>{original ? autorDe(original, aberto.title) : "Resposta"}</b>
                              <span>{original ? textoDe(original) || "Mensagem" : "Mensagem anterior, fora das últimas carregadas"}</span>
                            </button>
                          )}
                          <Midia chatId={aberto.id} m={m} />
                          {midiaNoBalao
                            ? comLinks(m.text ?? "")
                            : textoDe(m)
                              ? comLinks(textoDe(m))
                              : <i style={{ opacity: 0.6 }}>mensagem sem texto</i>}
                          <span className="cn-meta">
                            {m.edited && "editada · "}
                            {hora(m.date)}
                            {m.outgoing && <Icone nome={m.read ? "ticks" : "tick"} />}
                          </span>
                          {m.reactions.length > 0 && (
                            <div className="cn-reacoes">
                              {m.reactions.map((r) => (
                                <button key={r.emoji} type="button" aria-pressed={r.mine} onClick={() => reagir(m, r.emoji)}>
                                  {r.emoji} <span className="cn-num">{r.count}</span>
                                </button>
                              ))}
                            </div>
                          )}
                        </div>
                        <button
                          type="button"
                          className="cn-ib cn-acao-m"
                          aria-label="Ações da mensagem"
                          title="Ações (ou clique direito)"
                          onClick={(e) => {
                            const r = e.currentTarget.getBoundingClientRect();
                            abrirMenuMsg(m, r.left, r.bottom + 4);
                          }}
                        >
                          <Icone nome="mais" />
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}

            {!noFim && !buscaAberta && (
              <button type="button" className="cn-desce" aria-label="Ir para a última mensagem" onClick={irProFim}>
                <Icone nome="desce" />
                {novas > 0 && <span className="cn-badge">{novas}</span>}
              </button>
            )}

            {erroMsgs && <p className="cn-erro">{erroMsgs}</p>}

            <form className="cn-escrever" onSubmit={enviar}>
              <div className="cn-escrever-col">
                {(respondendo || editando) && (
                  <div className="cn-faixa">
                    <Icone nome={editando ? "editar" : "responder"} />
                    <div>
                      <b>{editando ? "Editando mensagem" : `Respondendo a ${autorDe(respondendo!, aberto.title)}`}</b>
                      <span>{textoDe((editando ?? respondendo)!) || "Mensagem"}</span>
                    </div>
                    <button
                      type="button"
                      className="cn-ib"
                      aria-label="Cancelar (Esc)"
                      title="Cancelar (Esc)"
                      onClick={() => {
                        if (editando) setTexto("");
                        setRespondendo(null);
                        setEditando(null);
                      }}
                    >
                      <Icone nome="fechar" />
                    </button>
                  </div>
                )}
                {anexo && (
                  <div className="cn-faixa">
                    {anexo.mime.startsWith("image/") ? (
                      // eslint-disable-next-line @next/next/no-img-element -- prévia local (data URL)
                      <img src={anexo.dataUrl} alt="" />
                    ) : (
                      <Icone nome="arquivo" />
                    )}
                    <div>
                      <b>{anexo.mime.startsWith("image/") ? "Foto pronta para enviar" : "Arquivo pronto para enviar"}</b>
                      <span>{anexo.nome}</span>
                    </div>
                    <button type="button" className="cn-ib" aria-label="Tirar anexo" onClick={() => setAnexo(null)}>
                      <Icone nome="fechar" />
                    </button>
                  </div>
                )}
                <div className="cn-caixa">
                  <button
                    type="button"
                    className="cn-ib"
                    aria-label="Anexar foto ou arquivo"
                    title="Anexar foto ou arquivo (ou cole com Ctrl+V)"
                    onClick={() => arquivoRef.current?.click()}
                  >
                    <Icone nome="clipe" />
                  </button>
                  <input
                    ref={arquivoRef}
                    type="file"
                    hidden
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      if (f) anexar(f);
                      e.target.value = "";
                    }}
                  />
                  <textarea
                    ref={campoRef}
                    value={texto}
                    rows={1}
                    onChange={(e) => setTexto(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Escape") {
                        if (editando) setTexto("");
                        setRespondendo(null);
                        setEditando(null);
                        setPaleta(false);
                      }
                      // Seta pra cima com a caixa vazia edita a sua última mensagem, como no Telegram.
                      if (e.key === "ArrowUp" && !texto && !anexo) {
                        const minha = [...msgs].reverse().find((m) => m.outgoing && m.kind === "text");
                        if (minha) {
                          e.preventDefault();
                          iniciarEdicao(minha);
                        }
                      }
                      if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                        e.preventDefault();
                        enviar();
                      }
                    }}
                    placeholder={placeholder}
                    aria-label="Mensagem"
                  />
                  <button
                    type="button"
                    className="cn-ib"
                    aria-label="Emoji"
                    aria-expanded={paleta}
                    onClick={() => setPaleta((p) => !p)}
                  >
                    <Icone nome="emoji" />
                  </button>
                  {paleta && (
                    <div className="cn-paleta" role="dialog" aria-label="Emojis">
                      {EMOJIS.map((em) => (
                        <button
                          key={em}
                          type="button"
                          onClick={() => {
                            const c = campoRef.current;
                            const ini = c?.selectionStart ?? texto.length;
                            const fim = c?.selectionEnd ?? texto.length;
                            setTexto(texto.slice(0, ini) + em + texto.slice(fim));
                            c?.focus();
                          }}
                        >
                          {em}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              </div>
              <button
                type="submit"
                className="cn-enviar"
                disabled={enviando || (!texto.trim() && !anexo)}
                aria-busy={enviando}
                aria-label={editando ? "Salvar edição" : "Enviar"}
              >
                {enviando ? <Giro /> : <Icone nome={editando ? "tick" : "enviar"} />}
              </button>
            </form>
            {arrastando && <div className="cn-arrastar">Solte para anexar</div>}
          </>
        ) : (
          <div className="cn-vazio">
            <b>Escolha um chat</b>
            As mensagens saem pelo Telegram do proprietário. Clique direito num chat ou numa mensagem para ver as ações.
          </div>
        )}
      </section>

      {/* ── Emissão ── */}
      <aside className="cn-painel" aria-label="Painel de emissão">
        <button type="button" className="cn-ib cn-fechar-painel" aria-label="Fechar painel de emissão" onClick={() => setPainel(false)}>
          <Icone nome="fechar" />
        </button>
        <PainelEmissao
          key={`${abertoId}-${inicialPainel?.programa}-${inicialPainel?.milhas}-${inicialPainel?.cpfs}`}
          contas={contas}
          hoje={hoje}
          semSaldo={semSaldo}
          inicial={inicialPainel}
          origem={origemPainel}
          privado={aberto?.kind === "private"}
          chatId={abertoId}
          doDemandante={doDemandante}
        />
        <RespostasOferta onAbrir={abrirDaOferta} />
      </aside>

      {/* ── Menu da mensagem ── */}
      {menuMsg && (
        <>
          <div className="cn-menu-fundo" onClick={() => setMenuMsg(null)} onContextMenu={(e) => (e.preventDefault(), setMenuMsg(null))} />
          <div
            className="cn-menu"
            style={{ left: menuMsg.x, top: Math.max(8, menuMsg.y) }}
            onKeyDown={(e) => e.key === "Escape" && setMenuMsg(null)}
          >
            <div className="cn-emojis" role="group" aria-label="Reagir">
              {REACOES.map((em) => (
                <button
                  key={em}
                  type="button"
                  aria-pressed={menuMsg.m.reactions.some((r) => r.mine && r.emoji === em)}
                  aria-label={`Reagir com ${em}`}
                  onClick={() => reagir(menuMsg.m, em)}
                >
                  {em}
                </button>
              ))}
            </div>
            <div className="cn-itens" role="menu">
              <button type="button" role="menuitem" autoFocus onClick={() => responderA(menuMsg.m)}>
                <Icone nome="responder" />
                Responder
              </button>
              {(menuMsg.m.text || menuMsg.m.file?.mime.startsWith("image/")) && (
                <button type="button" role="menuitem" onClick={() => copiar(menuMsg.m)}>
                  <Icone nome="copiar" />
                  {menuMsg.m.file?.mime.startsWith("image/") ? "Copiar foto" : "Copiar texto"}
                </button>
              )}
              {menuMsg.m.outgoing && menuMsg.m.kind === "text" && (
                <button type="button" role="menuitem" onClick={() => iniciarEdicao(menuMsg.m)}>
                  <Icone nome="editar" />
                  Editar
                </button>
              )}
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  setBuscaEnc("");
                  setEncaminhando(menuMsg.m);
                  setMenuMsg(null);
                }}
              >
                <Icone nome="encaminhar" />
                Encaminhar
              </button>
              <button type="button" role="menuitem" onClick={() => acaoMsg(menuMsg.m, { acao: "fixar" }, "Mensagem fixada")}>
                <Icone nome="pin" />
                Fixar
              </button>
              {aberto && !naoLido(aberto) && (
                <button type="button" role="menuitem" onClick={() => (setMenuMsg(null), marcarLido(aberto, false))}>
                  <Icone nome="naolido" />
                  Marcar como não lido
                </button>
              )}
              <hr />
              <button type="button" role="menuitem" className="perigo" onClick={() => apagar(menuMsg.m)}>
                <Icone nome="apagar" />
                Apagar
              </button>
            </div>
          </div>
        </>
      )}

      {/* ── Menu do chat (clique direito na lista) ── */}
      {menuChat && (
        <>
          <div className="cn-menu-fundo" onClick={() => setMenuChat(null)} onContextMenu={(e) => (e.preventDefault(), setMenuChat(null))} />
          <div className="cn-menu" style={{ left: menuChat.x, top: menuChat.y }} onKeyDown={(e) => e.key === "Escape" && setMenuChat(null)}>
            <div className="cn-itens" role="menu">
              <button type="button" role="menuitem" autoFocus onClick={() => marcarLido(menuChat.c, naoLido(menuChat.c))}>
                <Icone nome={naoLido(menuChat.c) ? "lido" : "naolido"} />
                {naoLido(menuChat.c) ? "Marcar como lido" : "Marcar como não lido"}
              </button>
              {admin && menuChat.c.kind !== "channel" && (
                <button type="button" role="menuitem" onClick={() => alternarLiberado(menuChat.c)}>
                  <Icone nome="tick" />
                  {menuChat.c.kind === "group"
                    ? menuChat.c.liberado ? "Fechar para a equipe" : "Liberar para a equipe"
                    : menuChat.c.liberado ? "Esconder da equipe" : "Mostrar para a equipe"}
                </button>
              )}
            </div>
          </div>
        </>
      )}

      {/* ── Encaminhar ── */}
      <dialog ref={encRef} className="cn-dialogo" onClose={() => setEncaminhando(null)} aria-label="Encaminhar mensagem">
        {encaminhando && (
          <div className="cn-dialogo-in">
            <header>
              Encaminhar para…
              <button type="button" className="cn-ib" aria-label="Fechar" onClick={() => encRef.current?.close()}>
                <Icone nome="fechar" />
              </button>
            </header>
            <label className="cn-campo-busca">
              <Icone nome="busca" />
              <input autoFocus value={buscaEnc} onChange={(e) => setBuscaEnc(e.target.value)} placeholder="Buscar chat" aria-label="Buscar chat" />
            </label>
            <ul>
              {(chats ?? [])
                .filter((c) => !buscaEnc.trim() || c.title.toLowerCase().includes(buscaEnc.trim().toLowerCase()))
                .slice(0, 60)
                .map((c) => (
                  <li key={c.id}>
                    <button type="button" className="cn-chat" onClick={() => encaminharPara(c)}>
                      <Avatar nome={c.title} cor={corDe(c.id)} src={fotoDoChat(c)} className="cn-av cn-av-p" />
                      <span className="cn-chat-nome">{c.title}</span>
                      <span />
                      <span className="cn-chat-prev">{c.kind === "group" ? "grupo" : "privado"}</span>
                    </button>
                  </li>
                ))}
            </ul>
          </div>
        )}
      </dialog>

      {aviso && (
        <div className="cn-toast" role="status">
          {aviso}
        </div>
      )}
    </div>
  );
}

/** Cotação que o bot fez no grupo para quem está falando no privado (no estilo do print do proprietário, 09/12/2026). */
function AvisoDemanda({
  c,
  antes,
  onDispensar,
  onUsar,
}: {
  c: CotacaoBot;
  antes: CotacaoBot[];
  onDispensar: () => void;
  onUsar: () => void;
}) {
  return (
    <div className="cn-demanda" role="status" aria-label="Demanda deste cliente no grupo">
      <div className="cn-demanda-cab">
        <b>
          <Icone nome="pin" className="cn-i" />
          Demanda no grupo
        </b>
        <span>
          {c.chatTitle ?? "grupo"} · {haQuanto(c.at)}
        </span>
        <button type="button" className="cn-ib" aria-label="Dispensar aviso" title="Dispensar" onClick={onDispensar}>
          <Icone nome="fechar" />
        </button>
      </div>
      <div className="cn-demanda-linha">
        <span>{pedidoDaCotacao(c) || "Pedido"}</span>
        <small>
          {c.acceptedPrice != null && (
            <>
              paga <b className="cn-num">{reais(c.acceptedPrice)}</b>
            </>
          )}
          {c.acceptedPrice != null && c.calculatedPrice != null && " · "}
          {c.calculatedPrice != null && (
            <>
              nosso <b className="nosso cn-num">{reais(c.calculatedPrice)}</b>
            </>
          )}
        </small>
      </div>
      <div className="cn-demanda-rot">{c.origem === "equipe" ? "ele pediu" : "bot cotou"}</div>
      <blockquote>“{c.text}”</blockquote>
      {c.reply && (
        <div className="cn-demanda-rot">
          respondemos: <span className="cn-demanda-resp">{c.reply}</span>
        </div>
      )}
      {antes.length > 0 && (
        <div className="cn-demanda-antes">
          antes: {antes.map((a) => `${pedidoDaCotacao(a)} (${haQuanto(a.at)})`).join(" · ")}
        </div>
      )}
      {programaDaCotacao(c.program) && (
        <div className="cn-demanda-acoes">
          <button type="button" className="cn-btn ouro" onClick={onUsar}>
            Ver conta para emitir
          </button>
        </div>
      )}
    </div>
  );
}

/** Foto aparece na conversa (clique amplia); outros arquivos viram link. */
function Midia({ chatId, m }: { chatId: number; m: MensagemCentral }) {
  const ampliada = useRef<HTMLDialogElement>(null);
  if (!m.file) return null;
  const url = `/api/central/chats/${chatId}/mensagens/${m.id}/arquivo`;
  const alt = m.text || "Foto do chat";
  if (m.file.mime.startsWith("image/")) {
    return (
      <>
        <button type="button" className="cn-foto" onClick={() => ampliada.current?.showModal()} aria-label="Ampliar foto">
          {/* eslint-disable-next-line @next/next/no-img-element -- arquivo privado servido pela própria rota */}
          <img src={url} alt={alt} loading="lazy" />
        </button>
        <dialog
          ref={ampliada}
          className="cn-foto-grande"
          onClick={(e) => e.target === e.currentTarget && e.currentTarget.close()}
        >
          {/* eslint-disable-next-line @next/next/no-img-element -- mesma rota da miniatura */}
          <img src={url} alt={alt} />
        </dialog>
      </>
    );
  }
  // Áudio e mensagem de voz tocam no próprio balão, como no Telegram (preload none: só baixa no play).
  if (m.file.mime.startsWith("audio/")) {
    return <audio className="cn-audio" controls preload="none" src={url} aria-label={m.file.name ?? "Áudio"} />;
  }
  if (m.file.mime.startsWith("video/")) {
    // GIF e figurinha animada rodam sozinhos, sem som e em loop, como no Telegram; vídeo só baixa no play.
    return m.kind === "animation" || m.kind === "sticker" ? (
      <video className="cn-video" src={url} autoPlay muted loop playsInline aria-label={ROTULO_MIDIA[m.kind]} />
    ) : (
      <video className="cn-video" src={url} controls preload="none" playsInline aria-label={m.file.name ?? "Vídeo"} />
    );
  }
  return (
    <a href={url} target="_blank" rel="noreferrer" className="cn-arquivo">
      <Icone nome="arquivo" />
      <span>{m.file.name ?? "arquivo"}</span>
    </a>
  );
}

const milheiro = (v: number) => v.toLocaleString("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const horaDe = (iso: string) => new Date(iso).toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" });
const linhaUnica = (t: string) => t.split(/\s+/).filter(Boolean).join(" ");

/**
 * Respostas que os balcões dão às nossas ofertas de compra ("COMPRO SMILES 48.8K 1 CPF 16"), de
 * todos os grupos onde a oferta foi postada, da mais barata à mais cara. Tempo real: a consulta
 * fica aberta no telegram-central e volta assim que alguém cita a oferta (pedido do proprietário, 09/12/2026).
 */
function RespostasOferta({
  onAbrir,
}: {
  onAbrir: (chat: { id: number; title: string; kind: "private" | "group" }, msgId?: number) => void;
}) {
  const [ofertas, setOfertas] = useState<OfertaCompra[] | null>(null);
  const [online, setOnline] = useState(true);
  const [escolhida, setEscolhida] = useState<string | null>(null);
  // Respostas já vistas: a que chega depois pisca uma vez. null até a primeira carga.
  const vistasRef = useRef<Set<string> | null>(null);
  const [novas, setNovas] = useState<Set<string>>(() => new Set());

  useEffect(() => {
    const parar = new AbortController();
    (async () => {
      let v = -1;
      while (!parar.signal.aborted) {
        try {
          const r = await api<{ v: number; offers: OfertaCompra[] }>(`/api/central/ofertas?desde=${v}`, {
            signal: parar.signal,
          });
          const chaves = r.offers.flatMap((o) => o.replies.map((x) => `${x.chatId}:${x.messageId}`));
          const vistas = vistasRef.current;
          if (vistas) setNovas(new Set(chaves.filter((k) => !vistas.has(k))));
          vistasRef.current = new Set(chaves);
          setOfertas(r.offers);
          setOnline(true);
          v = r.v;
        } catch {
          if (parar.signal.aborted) return;
          setOnline(false);
          await new Promise((ok) => setTimeout(ok, 5000)); // serviço fora: tenta de novo sem martelar
        }
      }
    })();
    return () => parar.abort();
  }, []);

  const oferta = ofertas?.find((o) => o.text === escolhida) ?? ofertas?.[0];
  const comPreco = oferta?.replies.filter((r) => r.price !== null) ?? [];
  const semPreco = oferta?.replies.filter((r) => r.price === null) ?? [];
  const melhor = comPreco[0]?.price;
  const balcoes = new Set(oferta?.posts.map((p) => p.chatId)).size;

  const linha = (r: RespostaOferta) => {
    const nome = r.senderName ?? "Sem nome";
    const acima = oferta?.price != null && r.price != null ? r.price - oferta.price : null;
    return (
      <li key={`${r.chatId}:${r.messageId}`} className={novas.has(`${r.chatId}:${r.messageId}`) ? "nova" : undefined}>
        <button
          type="button"
          className={`cn-resp ${r.price !== null && r.price === melhor ? "melhor" : ""}`}
          title={`Abrir no grupo: “${r.text}”`}
          onClick={() => onAbrir({ id: r.chatId, title: r.chatTitle ?? "Grupo", kind: "group" }, r.messageId)}
        >
          {r.price !== null ? (
            <span className="cn-resp-preco cn-num">
              {milheiro(r.price)}
              {acima !== null && (
                <small className={acima <= 0 ? "ok" : undefined}>{acima <= 0 ? "seu preço" : `+${milheiro(acima)}`}</small>
              )}
            </span>
          ) : (
            <Avatar
              nome={nome}
              cor={corDe(r.senderId)}
              src={r.senderPhoto ? `/api/central/chats/${r.chatId}/perfil?de=${r.senderId}&v=${r.senderPhoto}` : undefined}
              className="cn-av cn-av-m"
            />
          )}
          <span className="cn-resp-quem">
            <b style={{ color: corDoNome(r.senderId) }}>{nome}</b>
            <small>
              {horaDe(r.at)} · {r.chatTitle ?? "grupo"}
            </small>
            {r.price === null && <q>{r.text}</q>}
            {(r.private || r.answered) && (
              <span className="cn-resp-tags">
                {r.private && (
                  <span className="cn-tag" title={r.private.lastAt ? `Último papo no privado: ${haQuanto(new Date(r.private.lastAt * 1000).toISOString())}` : undefined}>
                    Já negociamos
                  </span>
                )}
                {r.answered && <span className="cn-tag neutra">Respondido</span>}
              </span>
            )}
          </span>
        </button>
        <button
          type="button"
          className="cn-ib cn-resp-pv"
          aria-label={`Conversar com ${nome} no privado`}
          title="Chamar no privado"
          onClick={() => onAbrir({ id: r.senderId, title: nome, kind: "private" })}
        >
          <Icone nome="responder" />
        </button>
      </li>
    );
  };

  return (
    <section className="cn-ofertas" aria-labelledby="cn-ofertas-tit">
      <h2 id="cn-ofertas-tit">
        Respostas da oferta
        <span className={`cn-aovivo ${online ? "" : "off"}`} role="status">
          {online ? "ao vivo" : "reconectando…"}
        </span>
      </h2>

      {ofertas === null ? (
        <p className="cn-nota">Procurando suas ofertas nos balcões…</p>
      ) : !oferta ? (
        <p className="cn-nota">
          Nenhuma oferta nas últimas 12 h. Poste uma mensagem começando com <b>COMPRO</b> nos balcões e as respostas de
          todos os grupos aparecem aqui, da mais barata à mais cara.
        </p>
      ) : (
        <>
          {ofertas.length > 1 && (
            <div className="cn-ofertas-abas" role="group" aria-label="Ofertas das últimas 12 h">
              {ofertas.map((o) => (
                <button key={o.text} type="button" aria-pressed={o === oferta} onClick={() => setEscolhida(o.text)}>
                  <span>{linhaUnica(o.text).replace(/^compro\s+/i, "")}</span>
                  <span className="cn-num">{o.replies.length}</span>
                </button>
              ))}
            </div>
          )}
          <div className="cn-oferta">
            <p>{linhaUnica(oferta.text)}</p>
            <small>
              {balcoes} {balcoes === 1 ? "balcão" : "balcões"} · {horaDe(oferta.at)} ·{" "}
              {oferta.replies.length === 0
                ? "sem resposta ainda"
                : `${oferta.replies.length} ${oferta.replies.length === 1 ? "resposta" : "respostas"}`}
            </small>
          </div>
          {comPreco.length > 0 && (
            <ol className="cn-resps" aria-label="Respostas com preço, da mais barata à mais cara">
              {comPreco.map(linha)}
            </ol>
          )}
          {semPreco.length > 0 && (
            <>
              <h3 className="cn-resps-sub">Sem preço</h3>
              <ul className="cn-resps">{semPreco.map(linha)}</ul>
            </>
          )}
          {oferta.replies.length === 0 && (
            <p className="cn-nota">Esperando os balcões responderem. Quem citar a oferta aparece aqui na hora.</p>
          )}
        </>
      )}
    </section>
  );
}
