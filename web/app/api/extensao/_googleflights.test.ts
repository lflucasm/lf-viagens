/**
 * Testes do cliente do Google Flights (parser, casamento por chave e cache).
 *   node --test web/app/api/extensao/_googleflights.test.ts
 * Sem rede: a resposta do Google é montada à mão no formato real (envelope
 * `wrb.fr` → JSON em string → [voos, preço]).
 */
import test from "node:test";
import assert from "node:assert/strict";
import { acharReferencia, parseGoogle, refSuspeita, referenciaRota, _limparCacheGoogle } from "./_googleflights.ts";

// Perna no formato do Google: índices 3/6 aeroportos, 8/10 hora, 20/21 data, 22 [cia, número].
function perna(de: string, para: string, saida: number[], chegada: number[]) {
  const l: unknown[] = Array(31).fill(null);
  l[3] = de;
  l[6] = para;
  l[8] = saida;
  l[10] = chegada;
  l[20] = [2026, 12, 20];
  l[21] = [2026, 12, 20];
  l[22] = ["LA", "3193", null, "LATAM"];
  return l;
}

// Token de preço (protobuf em base64) com a moeda: \x1a\x03BRL.
const tokenBRL = Buffer.from([0x0a, 0x00, 0x1a, 0x03, 0x42, 0x52, 0x4c]).toString("base64");

function resposta(voos: { legs: unknown[][]; preco: number; token?: string }[]) {
  const interno = [null, null, [voos.map((v) => [[null, null, v.legs], [[null, v.preco], v.token ?? tokenBRL]])]];
  return ")]}'\n" + JSON.stringify([["wrb.fr", null, JSON.stringify(interno)]]);
}

const direto = { legs: [perna("GRU", "GIG", [6, 40], [7, 40])], preco: 794 };
const conexao = {
  legs: [perna("GRU", "BSB", [6, 0], [7, 40]), perna("BSB", "SSA", [11, 30], [13, 45])],
  preco: 1124,
};

test("parseGoogle: chave usa 1º aeroporto/partida e último destino/chegada", () => {
  const voos = parseGoogle(resposta([direto, conexao]));
  assert.deepEqual(
    voos.map((v) => [v.chave, v.preco, v.moeda]),
    [
      ["GRU-GIG-0640-0740", 794, "BRL"],
      ["GRU-SSA-0600-1345", 1124, "BRL"],
    ],
  );
});

test("parseGoogle: ErrorResponse (IP limitado) lança, não devolve lista vazia", () => {
  const erro = ")]}'\n" + JSON.stringify([["wrb.fr", null, null, null, null, [13, null, [["type.googleapis.com/travel.frontend.flights.ErrorResponse"]]]]]);
  assert.throws(() => parseGoogle(erro), /sem dados de voo/);
});

test("acharReferencia: exata; sem chegada só casa se for inequívoco", () => {
  const mapa = new Map([
    ["GRU-GIG-0640-0740", 794],
    ["GRU-GIG-1720-1825", 820],
    ["GRU-GIG-1720-1930", 900],
  ]);
  assert.equal(acharReferencia(mapa, "GRU-GIG-0640-0740"), 794);
  assert.equal(acharReferencia(mapa, "GRU-GIG-0640-"), 794); // só um voo parte às 06:40
  assert.equal(acharReferencia(mapa, "GRU-GIG-1720-"), null); // dois partem às 17:20: ambíguo
  assert.equal(acharReferencia(mapa, "GRU-GIG-0000-0100"), null);
});

test("referenciaRota: rotas diferentes não compartilham cache; moeda ≠ BRL é ignorada", async () => {
  _limparCacheGoogle();
  const original = globalThis.fetch;
  const chamadas: string[] = [];
  const tokenUSD = Buffer.from([0x1a, 0x03, 0x55, 0x53, 0x44]).toString("base64");
  globalThis.fetch = (async (_url: unknown, init?: RequestInit) => {
    const corpoReq = decodeURIComponent(String(init?.body));
    chamadas.push(corpoReq);
    const usd = corpoReq.includes("SSA");
    return new Response(resposta([{ ...direto, token: usd ? tokenUSD : tokenBRL }]));
  }) as typeof fetch;
  try {
    const a = await referenciaRota("GRU", "GIG", "2026-12-20");
    const b = await referenciaRota("GRU", "SSA", "2026-12-20");
    const c = await referenciaRota("GRU", "GIG", "2026-12-20"); // do cache
    assert.equal(a?.get("GRU-GIG-0640-0740"), 794);
    assert.equal(b, null); // veio em USD
    assert.equal(c, a);
    assert.equal(chamadas.length, 2, "uma ida ao Google por rota; a 3ª chamada veio do cache");
    assert.ok(chamadas[0].includes("GIG") && chamadas[1].includes("SSA"));
  } finally {
    globalThis.fetch = original;
  }
});

test("refSuspeita: Google acima da cia (taxa faltando) avisa; agência mais barata não", () => {
  assert.equal(refSuspeita(2246.9, 2309.04), true); // caso real da GOL: faltava a taxa de embarque
  assert.equal(refSuspeita(2309.04, 2309.04), false);
  assert.equal(refSuspeita(2309.04, 2100), false); // agência mais barata: normal
  assert.equal(refSuspeita(100, 100.5), false); // ruído
  assert.equal(refSuspeita(null, 500), false);
});
