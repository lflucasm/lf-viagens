/**
 * Rodar com: node --test web/app/api/whatsapp/_whatsapp.test.ts
 * Só as funções puras; as rotas fazem I/O (Supabase, OpenAI, Telegram, OpenWA).
 */
import test from "node:test";
import assert from "node:assert/strict";
import { createHmac } from "node:crypto";
import { assinaturaValida, extrairMensagem, montarSistema, SEM_RESPOSTA } from "./_whatsapp.ts";

const assinar = (corpo: string, segredo: string) => "sha256=" + createHmac("sha256", segredo).update(corpo).digest("hex");

test("assinaturaValida: aceita a assinatura certa e recusa as outras", () => {
  const corpo = '{"event":"message.received"}';
  assert.equal(assinaturaValida(corpo, assinar(corpo, "segredo"), "segredo"), true);
  assert.equal(assinaturaValida(corpo, assinar(corpo, "outro"), "segredo"), false);
  assert.equal(assinaturaValida(corpo + " ", assinar(corpo, "segredo"), "segredo"), false);
  assert.equal(assinaturaValida(corpo, null, "segredo"), false);
  assert.equal(assinaturaValida(corpo, "sha256=zz", "segredo"), false);
  assert.equal(assinaturaValida(corpo, assinar(corpo, ""), undefined), false); // sem segredo configurado, nada passa
});

const base = { event: "message.received", data: { id: "A1", chatId: "5511@c.us", body: " oi ", type: "text", kind: "individual", contact: { pushName: "Ana" } } };

test("extrairMensagem: texto recebido vira mensagem", () => {
  assert.deepEqual(extrairMensagem(base), { id: "A1", chatId: "5511@c.us", texto: "oi", nome: "Ana" });
});

test("extrairMensagem: ignora o que não é texto recebido de conversa", () => {
  assert.equal(extrairMensagem({ ...base, event: "message.sent" }), null);
  assert.equal(extrairMensagem({ ...base, data: { ...base.data, fromMe: true } }), null);
  assert.equal(extrairMensagem({ ...base, data: { ...base.data, type: "image" } }), null);
  assert.equal(extrairMensagem({ ...base, data: { ...base.data, kind: "status" } }), null);
  assert.equal(extrairMensagem({ ...base, data: { ...base.data, body: "  " } }), null);
  assert.equal(extrairMensagem(null), null);
});

test("extrairMensagem: sem chatId usa from", () => {
  assert.equal(extrairMensagem({ ...base, data: { ...base.data, chatId: undefined, from: "1203@g.us" } })?.chatId, "1203@g.us");
});

test("montarSistema: inclui regras da conversa e a saída SEM_RESPOSTA", () => {
  const s = montarSistema({ nome: "Rafael", tipo: "cedente", instrucoes: "Trate por você." });
  assert.match(s, /Rafael \(cedente\)/);
  assert.match(s, /Trate por você/);
  assert.match(s, new RegExp(SEM_RESPOSTA));
  assert.doesNotMatch(montarSistema({ nome: "X", tipo: "grupo", instrucoes: null }), /Regras desta conversa/);
});
