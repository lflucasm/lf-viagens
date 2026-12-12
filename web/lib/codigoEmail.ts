/** E-mail cru que o Apps Script do hub (scripts/apps-script/email-gol.gs, acao "codigos") devolve. */
export type EmailHub = { id: string; data: string; de: string; para?: string; assunto: string; corpo: string };

/** Código de login lido de um e-mail do hub. `nome` é o "Olá FULANO" do e-mail — diz de qual conta é. */
export type CodigoEmail = { id: string; data: string; cia: string | null; nome: string | null; para: string | null; codigo: string };

const CIAS: [RegExp, string][] = [
  [/latam|lan\.com/i, "latam"],
  [/smiles/i, "smiles"],
  [/voeazul|tudoazul/i, "azul"],
  [/flytap|tapmiles/i, "tap"],
  [/livelo/i, "livelo"],
  [/esfera/i, "esfera"],
];

// Primeiro número de 4 a 8 dígitos depois da frase do código ("Seu código de verificação é 500999"),
// nunca o "código de reserva". Pula números curtos no meio ("válido por 5 minutos. 742864", Smiles)
// e não pega pedaço de data, hora, CEP ou número maior.
const FRASE = /(?:c[oó]digo(?!\s+d[ae]\s+reserva)|token|senha tempor[aá]ria)/i;
const DEPOIS_DA_FRASE = new RegExp(FRASE.source + /[\s\S]{0,250}?(?<![\d\/.:-])(\d{4,8})(?![\d\/:-]|[.,]\d)/.source, "i");

export function extrairCodigo(e: EmailHub): CodigoEmail | null {
  // Sem os links: o "Ver no seu navegador" da LATAM vem antes do código e pode ter número na URL.
  const texto = `${e.assunto}\n${e.corpo}`.replace(/\S*https?:\/\/\S*/g, " ");
  const codigo = texto.match(DEPOIS_DA_FRASE)?.[1];
  if (!codigo) return null;
  // "Olá FULANO," (LATAM) ou o nome todo em maiúsculas antes da vírgula, "FULANO, use esse código" (Smiles).
  const nome = (e.corpo.match(/Ol[aá],?\s+([A-Za-zÀ-ÿ' ]{2,60}?)\s*[,!\n]/) ?? e.corpo.match(/([A-ZÀ-Þ]{2,}(?:[ '][A-ZÀ-Þ]{2,})+),/))?.[1]?.trim() || null;
  const cia = CIAS.find(([re]) => re.test(e.de))?.[1] ?? null;
  return { id: e.id, data: e.data, cia, nome, para: e.para ?? null, codigo };
}

/** Primeiro endereço do "para" ("Fulano <fulano@gmail.com>" → "fulano@gmail.com"): a conta que encaminhou ao hub. */
export const emailDe = (para: string | null) => para?.toLowerCase().match(/[^\s<>"',;]+@[^\s<>"',;]+/)?.[0] ?? null;
