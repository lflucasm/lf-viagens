// Lê a demanda de uma mensagem de chat ("59.988 latam 2cpf", "smiles 44,9k 1 cpf")
// para pré-preencher a sugestão de conta. Só os programas que a sugestão cobre.
// shortcut: regex simples, sem IA; se errar muito, usar o extract-text da extensão.

export type Demanda = { programa?: string; milhas?: number; cpfs?: number };

const PROGRAMAS: [RegExp, string][] = [
  [/\blatam|\bltm\b|\bmultiplus/i, "LATAM Pass"],
  [/\bsmiles|\bgol\b/i, "Smiles"],
];

function lerMilhas(t: string): number | undefined {
  // "44,9k" / "60k" / "60 mil"
  const k = t.match(/(\d{1,3}(?:[.,]\d{1,3})?)\s*(?:k|mil)\b/i);
  if (k) return Math.round(Number(k[1].replace(",", ".")) * 1000);
  // "59.988" / "120.000" / "59988" (4 a 7 dígitos). Data e hora ("15/01/2026",
  // "14:30") saem antes; com milhar ou 5+ dígitos tem preferência sobre ano solto.
  const semData = t.replace(/\d{1,2}[/:]\d{1,2}(?:[/:]\d{2,4})?/g, " ");
  const nums = [...semData.matchAll(/\b(\d{1,3}(?:\.\d{3})+|\d{4,7})\b/g)].map((m) => m[1]);
  const n = nums.find((x) => x.includes(".") || x.length >= 5) ?? nums.find((x) => !/^(19|20)\d\d$/.test(x));
  return n ? Number(n.replace(/\./g, "")) : undefined;
}

export function lerDemanda(texto: string): Demanda | null {
  const programa = PROGRAMAS.find(([re]) => re.test(texto))?.[1];
  if (!programa) return null;
  const cpf = texto.match(/(\d{1,2})\s*(?:cpfs?|pax|adt|adultos?|passageiros?)\b/i);
  return { programa, milhas: lerMilhas(texto.replace(cpf?.[0] ?? "", " ")), cpfs: cpf ? Number(cpf[1]) : undefined };
}

/** A demanda mais recente entre as mensagens recebidas (mais nova por último). */
export function ultimaDemanda(msgs: { outgoing: boolean; text: string }[]): Demanda | null {
  for (let i = msgs.length - 1; i >= 0; i--) {
    if (msgs[i].outgoing) continue;
    const d = lerDemanda(msgs[i].text);
    if (d) return d;
  }
  return null;
}
