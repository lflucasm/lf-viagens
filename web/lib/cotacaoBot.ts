// Formata a cotação que o bot respondeu no grupo (felip-ai) para o aviso da Central.
import type { CotacaoBot } from "@/app/api/central/_central";

/** Nome do programa como a sugestão de conta usa ("LATAM Pass", "Smiles"); outro programa fica de fora. */
export function programaDaCotacao(p: string | null): string | undefined {
  if (!p) return undefined;
  if (/latam|multiplus/i.test(p)) return "LATAM Pass";
  if (/smiles|gol/i.test(p)) return "Smiles";
  return undefined;
}

/** 59.988 → "60k", 44.900 → "44,9k" (como a equipe escreve no grupo). */
export function milharCurto(n: number): string {
  if (n < 1000) return n.toLocaleString("pt-BR");
  return `${(Math.round(n / 100) / 10).toLocaleString("pt-BR")}k`;
}

export const reais = (v: number) => `R$ ${v.toLocaleString("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

export function haQuanto(iso: string, agora = Date.now()): string {
  const min = Math.max(0, Math.round((agora - Date.parse(iso)) / 60_000));
  if (min < 1) return "agora";
  if (min < 60) return `há ${min} min`;
  const h = Math.round(min / 60);
  if (h < 24) return `há ${h} h`;
  const d = Math.round(h / 24);
  return `há ${d} ${d === 1 ? "dia" : "dias"}`;
}

/** "LATAM · 60k · 2 CPF" — só o que o bot conseguiu ler. */
export function pedidoDaCotacao(c: Pick<CotacaoBot, "program" | "quantity" | "cpfCount">): string {
  return [
    c.program?.toUpperCase(),
    c.quantity ? milharCurto(c.quantity) : null,
    c.cpfCount ? `${c.cpfCount} CPF` : null,
  ]
    .filter(Boolean)
    .join(" · ");
}
