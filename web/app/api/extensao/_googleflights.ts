/**
 * Preço de referência em dinheiro (R$) por voo, vindo do Google Flights.
 *
 * Cliente da API interna do Google (GetShoppingResults), portado do pacote npm
 * `google-flights-mcp` (ISC). Não é API oficial: o Google pode mudar o formato
 * ou limitar o IP (responde `ErrorResponse`), então tudo aqui degrada pra
 * "sem referência" em vez de quebrar o /precificar.
 *
 * O cache do pacote original usava `JSON.stringify(obj, Object.keys(obj).sort())`,
 * que descarta rota e data (campos aninhados) e devolvia a 1ª busca pra todas —
 * aqui a chave é explícita.
 */

const URL_GF =
  "https://www.google.com/_/FlightsFrontendUi/data/travel.frontend.flights.FlightsFrontendService/GetShoppingResults?hl=pt-BR&gl=BR&curr=BRL";

const MOEDAS = new Set(["USD", "EUR", "GBP", "BRL", "ARS", "CLP", "COP", "PEN", "MXN", "CAD", "CHF", "JPY"]);

export interface VooGoogle {
  preco: number;
  moeda: string | null;
  /** Mesma chave do content script: `ORIG-DEST-DEPHHMM-CHEGHHMM`. */
  chave: string;
}

function corpo(origem: string, destino: string, data: string): string {
  const segmento = [[[[origem, 0]]], [[[destino, 0]]], null, 0, null, null, data, null, null, null, null, null, null, null, 3];
  const payload = [
    [],
    [null, null, 2, null, [], 1, [1, 0, 0, 0], null, null, null, null, null, null, [segmento], null, null, null, 1, ...Array(10).fill(null), 0],
    2, // ordena pelo mais barato
    1,
    0,
    1,
  ];
  return `f.req=${encodeURIComponent(JSON.stringify([null, JSON.stringify(payload)]))}`;
}

const arr = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const num = (v: unknown) => (typeof v === "number" ? v : 0);
const str = (v: unknown) => (typeof v === "string" ? v : "");

function moedaDoToken(bloco: unknown[]): string | null {
  if (typeof bloco[1] !== "string") return null;
  const buf = Buffer.from(bloco[1], "base64");
  for (let i = 0; i < buf.length - 4; i++) {
    if (buf[i] === 0x1a && buf[i + 1] === 0x03) {
      const c = String.fromCharCode(buf[i + 2], buf[i + 3], buf[i + 4]);
      if (MOEDAS.has(c)) return c;
    }
  }
  return null;
}

const hhmm = (h: unknown[]) => `${String(h[0] ?? 0).padStart(2, "0")}${String(h[1] ?? 0).padStart(2, "0")}`;

/** Lê a resposta crua do Google. Lança se não achar dados de voo. */
export function parseGoogle(texto: string): VooGoogle[] {
  const externo = JSON.parse(texto.replace(/^\)\]\}'/, ""));
  if (!Array.isArray(externo)) throw new Error("formato: esperava array");
  let interno: unknown[] | null = null;
  for (const e of externo) {
    if (!Array.isArray(e) || typeof e[2] !== "string") continue;
    try {
      const j = JSON.parse(e[2]);
      if (Array.isArray(j) && (Array.isArray(j[2]) || Array.isArray(j[3]))) {
        interno = j;
        break;
      }
    } catch {
      // entrada que não é JSON: segue procurando
    }
  }
  if (!interno) throw new Error("sem dados de voo (Google mudou o formato ou limitou o IP)");
  const dados = interno;
  const brutos = [2, 3].flatMap((i) => {
    const bucket = dados[i];
    return Array.isArray(bucket) && Array.isArray(bucket[0]) ? (bucket[0] as unknown[]) : [];
  });
  const voos: VooGoogle[] = [];
  for (const b of brutos) {
    const entrada = arr(b);
    const legs = arr(arr(entrada[0])[2])
      .map(arr)
      .filter((l) => l.length >= 23 && typeof l[3] === "string" && typeof l[6] === "string");
    if (!legs.length) continue;
    const bloco = Array.isArray(entrada[1]) ? (entrada[1] as unknown[]) : null;
    const preco = bloco && Array.isArray(bloco[0]) ? num((bloco[0] as unknown[])[1]) : 0;
    if (!(preco > 0)) continue;
    const primeiro = legs[0];
    const ultimo = legs[legs.length - 1];
    voos.push({
      preco,
      moeda: bloco ? moedaDoToken(bloco) : null,
      chave: `${str(primeiro[3])}-${str(ultimo[6])}-${hhmm(arr(primeiro[8]))}-${hhmm(arr(ultimo[10]))}`,
    });
  }
  if (!voos.length) throw new Error("nenhum voo válido");
  return voos;
}

const espera = (ms: number) => new Promise((r) => setTimeout(r, ms));

/** Uma busca no Google, com até 3 tentativas (o Google recusa ~1 em 5 do IP da Vercel). */
async function buscarGoogle(origem: string, destino: string, data: string): Promise<VooGoogle[]> {
  let ultimoErro = "";
  for (let tentativa = 0; tentativa < 3; tentativa++) {
    if (tentativa) await espera(300 * tentativa);
    try {
      const r = await fetch(URL_GF, {
        method: "POST",
        headers: {
          Accept: "*/*",
          "Accept-Language": "pt-BR,pt;q=0.9",
          Origin: "https://www.google.com",
          Referer: "https://www.google.com/travel/flights",
          "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
          "User-Agent":
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        },
        body: corpo(origem, destino, data),
        signal: AbortSignal.timeout(6000),
      });
      if (!r.ok) {
        ultimoErro = `HTTP ${r.status}`;
        continue;
      }
      return parseGoogle(await r.text());
    } catch (e) {
      ultimoErro = e instanceof Error ? e.message : String(e);
    }
  }
  throw new Error(ultimoErro || "falhou");
}

// Cache em memória por instância (shortcut: some em cold start e não é dividido
// entre instâncias; subir pra tabela Supabase se o volume de buscas pedir).
const TTL_OK = 3 * 60 * 60 * 1000;
const TTL_FALHA = 2 * 60 * 1000;
const MAX_CACHE = 200;
const cache = new Map<string, { ate: number; mapa: Map<string, number> | null }>();

/** `chave → menor preço em R$` de todos os voos da rota/data. `null` = sem referência. */
export async function referenciaRota(origem: string, destino: string, data: string): Promise<Map<string, number> | null> {
  const k = `${origem}|${destino}|${data}`;
  const agora = Date.now();
  const guardado = cache.get(k);
  if (guardado && guardado.ate > agora) return guardado.mapa;

  let mapa: Map<string, number> | null = null;
  try {
    const m = new Map<string, number>();
    for (const v of await buscarGoogle(origem, destino, data)) {
      if (v.moeda !== "BRL") continue; // preço em outra moeda não serve de referência
      const atual = m.get(v.chave);
      if (atual === undefined || v.preco < atual) m.set(v.chave, v.preco);
    }
    mapa = m.size ? m : null;
  } catch (e) {
    console.warn(`[google-flights] ${k}: ${e instanceof Error ? e.message : e}`);
  }
  if (cache.size >= MAX_CACHE) cache.delete(cache.keys().next().value as string);
  cache.set(k, { ate: agora + (mapa ? TTL_OK : TTL_FALHA), mapa });
  return mapa;
}

/**
 * Acha o preço do voo no mapa do Google. Sem hora de chegada na chave (a cia não
 * mandou), aceita casar só por origem+destino+partida quando isso é inequívoco.
 */
export function acharReferencia(mapa: Map<string, number>, chave: string): number | null {
  const exato = mapa.get(chave);
  if (exato !== undefined) return exato;
  if (!chave.endsWith("-")) return null;
  const achados = [...mapa.entries()].filter(([k]) => k.startsWith(chave));
  return achados.length === 1 ? achados[0][1] : null;
}

/**
 * `chave do voo da cia → preço de referência (R$)` para a lista de voos de uma
 * busca. Uma consulta ao Google por rota+data (no máx. 3 por chamada) e teto
 * de 8 s: passou disso, volta vazio e o /precificar responde sem referência
 * (a consulta termina em segundo plano e deixa o cache quente pra próxima).
 */
export async function referenciasDosVoos(
  voos: readonly { chave: string; origem: string; destino: string; dataIda: string; moeda?: string }[],
  limiteMs = 8000,
): Promise<Map<string, number>> {
  const rotas = new Map<string, { origem: string; destino: string; data: string }>();
  for (const v of voos) {
    if ((v.moeda && v.moeda !== "BRL") || !/^\d{4}-\d{2}-\d{2}$/.test(v.dataIda)) continue;
    rotas.set(`${v.origem}|${v.destino}|${v.dataIda}`, { origem: v.origem, destino: v.destino, data: v.dataIda });
  }
  const mapas = new Map<string, Map<string, number> | null>();
  const trabalho = Promise.all(
    [...rotas.entries()].slice(0, 3).map(async ([k, r]) => {
      mapas.set(k, await referenciaRota(r.origem, r.destino, r.data));
    }),
  );
  await Promise.race([trabalho, espera(limiteMs)]);

  const out = new Map<string, number>();
  for (const v of voos) {
    const mapa = mapas.get(`${v.origem}|${v.destino}|${v.dataIda}`);
    const ref = mapa ? acharReferencia(mapa, v.chave) : null;
    if (ref != null) out.set(v.chave, ref);
  }
  return out;
}

/**
 * Dupla validação da tarifa da cia: o Google mostra o menor preço entre todos os
 * vendedores (a própria cia inclusive), então ele não deveria ficar acima do que
 * a cia cobra. Se ficar (mais de 1% e R$ 1), o valor lido da cia provavelmente
 * está sem alguma taxa, e o card avisa pra conferir. Preço de agência mais barato
 * que a cia é normal e não gera aviso.
 */
export function refSuspeita(refCia: number | null | undefined, refGoogle: number | null | undefined): boolean {
  return !!refCia && !!refGoogle && refGoogle > refCia * 1.01 && refGoogle - refCia > 1;
}

export function _limparCacheGoogle(): void {
  cache.clear();
}
