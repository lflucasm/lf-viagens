"use client";

import { useEffect, useState } from "react";
import type { CodigoEmail } from "@/lib/codigoEmail";
import { sugerirContas, type ContaEmissao, type Prioridade } from "@/lib/sugestaoConta";

const PROGRAMAS = ["LATAM Pass", "Smiles"];
const milhar = (n: number) => n.toLocaleString("pt-BR");
const soDigitos = (s: string) => s.replace(/\D/g, "").replace(/^0+(?=\d)/, "");
const ddmm = (iso: string) => `${iso.slice(8, 10)}/${iso.slice(5, 7)}`;

const ROTULO: Record<Prioridade, string> = {
  otima: "Ótima",
  boa: "Boa",
  media: "Média",
  baixa: "Baixa",
  sem_saldo: "Sem saldo",
};

export type DemandaPainel = { programa?: string; milhas?: number; cpfs?: number };

/**
 * Sugestão de conta enxuta da Central: só programa, milhas e CPF (sem adulto,
 * criança e bebê — pedido do proprietário). A tela de Emissão segue com a versão completa.
 * `inicial` vem da cotação do bot ou do chat; remonte com `key` para trocar.
 */
export function PainelEmissao({
  contas,
  hoje,
  semSaldo,
  inicial,
  origem,
  privado,
  chatId,
  doDemandante,
}: {
  contas: ContaEmissao[];
  hoje: string;
  semSaldo: number;
  inicial?: DemandaPainel;
  origem: string;
  /** Emissão é sempre no privado: em grupo o painel não sugere conta nem emite. */
  privado: boolean;
  chatId: number | null;
  doDemandante: { fotos: number[]; textos: string[] };
}) {
  const [programa, setPrograma] = useState(inicial?.programa ?? "LATAM Pass");
  const [milhas, setMilhas] = useState(inicial?.milhas ? milhar(inicial.milhas) : "");
  const [cpfs, setCpfs] = useState(inicial?.cpfs ?? 1);
  const [aberta, setAberta] = useState<string | null>(null);
  const [copiado, setCopiado] = useState<string | null>(null);
  const [avisoEmissor, setAvisoEmissor] = useState<string | null>(null);
  const [lendo, setLendo] = useState(false);
  const [lidoPrint, setLidoPrint] = useState<string | null>(null);

  async function lerPrint() {
    if (chatId === null) return;
    setLendo(true);
    setLidoPrint(null);
    try {
      const res = await fetch(`/api/central/chats/${chatId}/demanda`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(doDemandante),
      });
      const d = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(d.erro || `erro ${res.status}`);
      if (d.programa) setPrograma(d.programa);
      if (d.milhas) setMilhas(milhar(d.milhas));
      if (d.cpfs) setCpfs(Math.min(9, d.cpfs));
      setLidoPrint(
        d.milhas
          ? `Lido do print: ${d.resumo}${d.programa ? "" : ` — confira o programa (${d.cia || "cia não identificada"})`}`
          : "Não achei as milhas no print: digite à mão.",
      );
    } catch (e) {
      setLidoPrint(`Não consegui ler o print: ${(e as Error).message}`);
    } finally {
      setLendo(false);
    }
  }

  const qtd = Number(soDigitos(milhas)) || 0;
  const lista = qtd > 0 ? sugerirContas(contas, { programa, milhas: qtd, cpfs }, hoje) : [];
  const [melhor, ...outras] = lista;
  const servem = lista.filter((s) => s.prioridade !== "sem_saldo").length;

  async function copiar(nome: string) {
    try {
      await navigator.clipboard.writeText(nome);
      setCopiado(nome);
      setTimeout(() => setCopiado(null), 2000);
    } catch {
      window.prompt("Copie o nome:", nome);
    }
  }

  const detalhes = (s: (typeof lista)[number]) => (
    <>
      <dl>
        <div>
          <dt>Saldo</dt>
          <dd className="cn-num">{milhar(s.saldo)}</dd>
        </div>
        <div>
          <dt>{s.sobra < 0 ? "Faltam" : "Sobra depois"}</dt>
          <dd className="cn-num">{milhar(Math.abs(s.sobra))}</dd>
        </div>
        <div>
          <dt>CPFs livres depois</dt>
          <dd className="cn-num">
            {Math.max(0, s.cpfsDepois)} de {s.cpfLimite}
          </dd>
        </div>
        <div>
          <dt>Clube</dt>
          <dd>{s.clubeAtivo ? "ativo" : "não"}</dd>
        </div>
      </dl>
      {s.estoura && <p className="alerta">Estoura {-s.cpfsDepois} CPF: pode bloquear a conta.</p>}
      {s.proximaLiberacao && (
        <p className="cn-nota">
          {s.proximaLiberacao.qtd} CPF libera{s.proximaLiberacao.qtd > 1 ? "m" : ""} em {ddmm(s.proximaLiberacao.data)}
        </p>
      )}
      {s.prioridade !== "sem_saldo" && (
        <div className="cn-acoes-conta">
          {/* O clique é tratado pela extensão (panel-emissao.js): lê a demanda do chat aberto e emite logando nesta conta. */}
          <button
            type="button"
            className="cn-btn ouro"
            data-lf-emissor-conta={s.titular}
            data-lf-emissor-programa={programa}
            onClick={() =>
              setAvisoEmissor(
                document.documentElement.dataset.lfEmissor
                  ? `Emissor iniciado na conta ${s.titular} — acompanhe no painel Emissão da extensão.`
                  : "Extensão LF não encontrada nesta aba: instale ou atualize a extensão e recarregue a página.",
              )
            }
          >
            Emitir com esta conta
          </button>
          <button type="button" className="cn-btn contorno" onClick={() => copiar(s.titular)}>
            {copiado === s.titular ? "Nome copiado" : "Copiar nome"}
          </button>
        </div>
      )}
    </>
  );

  if (!privado)
    return (
      <div className="cn-painel-in">
        <h2>Emissão</h2>
        <p className="cn-nota">A sugestão de conta e a emissão ficam só na conversa privada com o demandante.</p>
        <CodigosEmail />
      </div>
    );

  return (
    <div className="cn-painel-in">
      <h2>
        Emissão <span>{origem}</span>
      </h2>
      <div className="cn-rotulo">
        Programa
        <div className="cn-seg" role="group" aria-label="Programa">
          {PROGRAMAS.map((p) => (
            <button key={p} type="button" aria-pressed={programa === p} onClick={() => setPrograma(p)}>
              {p}
            </button>
          ))}
        </div>
      </div>
      <div className="cn-dupla">
        <label className="cn-rotulo">
          Milhas
          <input
            className="cn-entrada cn-num"
            inputMode="numeric"
            placeholder="ex.: 60.000"
            value={milhas}
            onChange={(e) => setMilhas(soDigitos(e.target.value) ? milhar(Number(soDigitos(e.target.value))) : "")}
          />
        </label>
        <div className="cn-rotulo">
          CPF
          <div className="cn-passo">
            <button type="button" aria-label="Menos um CPF" onClick={() => setCpfs((n) => Math.max(1, n - 1))}>
              −
            </button>
            <span className="cn-num" aria-live="polite">
              {cpfs}
            </span>
            <button type="button" aria-label="Mais um CPF" onClick={() => setCpfs((n) => Math.min(9, n + 1))}>
              +
            </button>
          </div>
        </div>
      </div>

      {qtd === 0 && (doDemandante.fotos.length > 0 || doDemandante.textos.length > 0) && (
        <button type="button" className="cn-btn ouro" disabled={lendo} onClick={lerPrint}>
          {lendo ? "Lendo o print…" : "Ler milhas do print"}
        </button>
      )}
      {lidoPrint && <p className="cn-nota" role="status">{lidoPrint}</p>}
      {!melhor ? (
        <p className="cn-nota">
          {qtd > 0 ? `Não há conta ${programa} cadastrada.` : "Digite as milhas para ver a conta que melhor encaixa."}
        </p>
      ) : (
        <>
          <div className={`cn-conta ${melhor.prioridade !== "sem_saldo" ? "top" : ""}`}>
            <div className="cn-conta-cab">
              <span>{servem > 0 ? "Conta sugerida" : "Nenhuma conta com saldo"}</span>
              <span className={`cn-selo ${melhor.prioridade}`}>{ROTULO[melhor.prioridade]}</span>
            </div>
            <div className="cn-titular">{melhor.titular}</div>
            {detalhes(melhor)}
          </div>
          {outras.slice(0, 6).map((s) =>
            aberta === s.id ? (
              <div key={s.id} className="cn-conta">
                <div className="cn-conta-cab">
                  <button type="button" className="cn-titular" onClick={() => setAberta(null)}>
                    {s.titular}
                  </button>
                  <span className={`cn-selo ${s.prioridade}`}>{ROTULO[s.prioridade]}</span>
                </div>
                {detalhes(s)}
              </div>
            ) : (
              <button key={s.id} type="button" className="cn-alt" onClick={() => setAberta(s.id)} aria-expanded="false">
                <span>
                  <b>{s.titular}</b>
                  <small className="cn-num">
                    {milhar(s.saldo)} · {Math.max(0, s.cpfsDepois)} CPF livres depois
                  </small>
                </span>
                <span className={`cn-selo ${s.prioridade}`}>{ROTULO[s.prioridade]}</span>
              </button>
            ),
          )}
          {outras.length > 6 && <p className="cn-nota">Mais {outras.length - 6} contas na tela Emissão.</p>}
        </>
      )}
      {avisoEmissor && <p className="cn-nota" role="status">{avisoEmissor}</p>}
      {semSaldo > 0 && <p className="cn-nota">{semSaldo} contas sem saldo ficam ocultas.</p>}
      <CodigosEmail />
    </div>
  );
}

const haQuanto = (iso: string) => {
  const min = Math.round((Date.now() - Date.parse(iso)) / 60000);
  return min < 1 ? "agora" : `há ${min} min`;
};

/**
 * Códigos de login que chegaram no e-mail hub (últimos 30 min). Só consulta
 * com o bloco aberto, a cada 15 s — cada consulta lê o Gmail pelo Apps Script.
 */
function CodigosEmail() {
  const [aberto, setAberto] = useState(false);
  const [codigos, setCodigos] = useState<CodigoEmail[] | null>(null);
  const [falha, setFalha] = useState<string | null>(null);
  const [copiado, setCopiado] = useState<string | null>(null);

  useEffect(() => {
    if (!aberto) return;
    let vivo = true;
    const buscar = async () => {
      const res = await fetch("/api/central/codigos?minutos=30", { cache: "no-store" }).catch(() => null);
      const corpo = await res?.json().catch(() => null);
      if (!vivo) return;
      if (res?.ok && Array.isArray(corpo?.codigos)) {
        setCodigos(corpo.codigos);
        setFalha(null);
      } else setFalha(corpo?.erro ?? "Não consegui ler o e-mail hub");
    };
    buscar();
    const t = setInterval(buscar, 15_000);
    return () => {
      vivo = false;
      clearInterval(t);
    };
  }, [aberto]);

  async function copiar(c: CodigoEmail) {
    try {
      await navigator.clipboard.writeText(c.codigo);
      setCopiado(c.id);
      setTimeout(() => setCopiado(null), 2000);
    } catch {
      window.prompt("Copie o código:", c.codigo);
    }
  }

  return (
    <details className="cn-codigos" onToggle={(e) => setAberto(e.currentTarget.open)}>
      <summary>Códigos do e-mail</summary>
      {falha && <p className="alerta">{falha}</p>}
      {!falha && codigos === null && <p className="cn-nota">Lendo o e-mail hub…</p>}
      {codigos?.length === 0 && <p className="cn-nota">Nenhum código nos últimos 30 min.</p>}
      {codigos?.map((c) => (
        <div key={c.id} className="cn-codigo">
          <span>
            <b className="cn-num">{c.codigo}</b>
            <small>
              {(c.cia ?? "cia").toUpperCase()} · {c.nome ?? c.para ?? "conta?"} · {haQuanto(c.data)}
            </small>
          </span>
          <button type="button" className="cn-btn contorno" onClick={() => copiar(c)}>
            {copiado === c.id ? "Copiado" : "Copiar"}
          </button>
        </div>
      ))}
    </details>
  );
}
