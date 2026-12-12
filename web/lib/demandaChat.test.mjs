// node --experimental-strip-types --test lib/demandaChat.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { lerDemanda, ultimaDemanda } from "./demandaChat.ts";

test("formato do balcão", () => {
  assert.deepEqual(lerDemanda("59.988\nlatam\n2cpf\n25"), { programa: "LATAM Pass", milhas: 59988, cpfs: 2 });
  assert.deepEqual(lerDemanda("SMILES 44,9k 1 CPF"), { programa: "Smiles", milhas: 44900, cpfs: 1 });
  assert.deepEqual(lerDemanda("latam 60 mil 3 pax"), { programa: "LATAM Pass", milhas: 60000, cpfs: 3 });
});

test("data e hora não viram milhas", () => {
  assert.equal(lerDemanda("latam 15/01/2026 60.000 2cpf")?.milhas, 60000);
  assert.equal(lerDemanda("smiles voo 14:30 dia 2026 45000 1 cpf")?.milhas, 45000);
  assert.equal(lerDemanda("latam 2026 2cpf")?.milhas, undefined);
});

test("sem programa não é demanda", () => {
  assert.equal(lerDemanda("bom dia, tudo bem?"), null);
});

test("pega a recebida mais nova e ignora as nossas", () => {
  const msgs = [
    { outgoing: false, text: "smiles 30k 1cpf" },
    { outgoing: false, text: "latam 60k 2cpf" },
    { outgoing: true, text: "smiles 10k" },
  ];
  assert.equal(ultimaDemanda(msgs)?.programa, "LATAM Pass");
});
