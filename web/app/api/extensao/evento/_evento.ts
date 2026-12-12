// Validação do evento sem IA (mesma lista fechada da versão clientes, api/lib/plataforma/eventos.ts).

const TIPOS = ["preenchimento", "pagamento", "emissao", "facial"];
const CIAS = ["LATAM", "Smiles", "Azul", "TAP", "ComprarViagem"];

export interface Evento {
  tipo: string;
  cia: string | null;
  quantidade: number;
}

/** null = inválido. */
export function validarEvento(corpo: unknown): Evento | null {
  if (!corpo || typeof corpo !== "object") return null;
  const { tipo, cia, quantidade } = corpo as Record<string, unknown>;
  if (typeof tipo !== "string" || !TIPOS.includes(tipo)) return null;
  if (cia != null && (typeof cia !== "string" || !CIAS.includes(cia))) return null;
  const n = quantidade == null ? 1 : Number(quantidade);
  if (!Number.isInteger(n) || n < 1 || n > 50) return null;
  return { tipo, cia: (cia as string | undefined) ?? null, quantidade: n };
}
