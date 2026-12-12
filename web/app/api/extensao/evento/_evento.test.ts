import { test } from "node:test";
import assert from "node:assert/strict";
import { validarEvento } from "./_evento.ts";

test("validarEvento: lista fechada de tipo e cia, quantidade 1 a 50", () => {
  assert.deepEqual(validarEvento({ tipo: "pagamento", cia: "Smiles" }), { tipo: "pagamento", cia: "Smiles", quantidade: 1 });
  assert.equal(validarEvento({ tipo: "x" }), null);
  assert.equal(validarEvento({ tipo: "facial", cia: "Gol" }), null);
  assert.equal(validarEvento({ tipo: "emissao", quantidade: 51 }), null);
});
