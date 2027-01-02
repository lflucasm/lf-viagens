"""Revisao mensal da estrategia do Clube LATAM (Turbo Livelo -> LATAM).

Roda no dia 1 (revisao-clube.yml) e olha o mes que fechou. Calcula em Python os
numeros dos ultimos 6 meses (transferencias, bonus, CPM que chegou na LATAM,
vendas LATAM e margem por milheiro) mais o estado de hoje da aba Clubes (tabela
`turbo`). A IA so le esses numeros e escreve a revisao: o que funcionou, o que
melhorar, riscos, acoes do mes e o lucro possivel. Grava em `clube_revisoes`
(o painel mostra a ultima) e manda o resumo no Telegram.

Uso:
    python3 src/revisao_clube.py --plano          # so imprime, nao grava nem envia
    python3 src/revisao_clube.py                  # revisa o mes passado
    python3 src/revisao_clube.py --mes 2026-11
"""

import argparse
import datetime
import html
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import config
from volly import Volly
import alertas
import supabase_rest
import turbo_cloud as tc

MESES = 6
BRT = datetime.timezone(datetime.timedelta(hours=-3))
NOME_MES = ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto",
            "setembro", "outubro", "novembro", "dezembro")


def _n(x):
    try:
        return float(x or 0)
    except (TypeError, ValueError):
        return 0.0


def _meses_ate(mes, n):
    a, m = int(mes[:4]), int(mes[5:7])
    return ["%04d-%02d" % (a + (m - 1 - i) // 12, (m - 1 - i) % 12 + 1) for i in range(n - 1, -1, -1)]


def metricas_mes(contas, transferencias, emissoes, meses):
    """{mes: numeros} das transferencias Livelo -> LATAM e das vendas LATAM."""
    por_id = {c["id"]: c for c in contas}
    out = {m: {"transf": 0, "contas_transf": 0, "pontos": 0, "pontos_comprados": 0, "valor_compra": 0.0,
               "milhas_recebidas": 0, "custo_pontos": 0.0, "transf_sem_bonus_cheio": 0,
               "pontos_acima_de_100k_por_conta": 0, "bonus_perdido": 0, "custo_clube_estimado": 0.0,
               "vendas": 0, "milhas_vendidas": 0, "receita": 0.0, "lucro": 0.0, "custo_milhas": 0.0}
           for m in meses}
    por_conta_mes = {}
    for t in transferencias:
        m = (t.get("transfer_date") or "")[:7]
        if m not in out or t.get("is_draft"):
            continue
        if (por_id.get(t.get("source_account_id")) or {}).get("program") != "Livelo":
            continue
        if (por_id.get(t.get("destination_account_id")) or {}).get("program") != "LATAM Pass":
            continue
        b, pts = out[m], int(t.get("source_total_points") or 0)
        b["transf"] += 1
        b["pontos"] += pts
        b["pontos_comprados"] += int(t.get("source_points_purchased") or 0)
        b["valor_compra"] += _n(t.get("source_purchase_amount"))
        b["milhas_recebidas"] += int(t.get("destination_miles") or 0)
        b["custo_pontos"] += pts * _n(t.get("source_cpm")) / 1000
        if _n(t.get("bonus_percentage")) < tc.BONUS * 100:
            b["transf_sem_bonus_cheio"] += 1
        k = (m, t.get("destination_account_id"))
        x = por_conta_mes.setdefault(k, [0, 0.0])
        x[0] += pts
        x[1] += int(t.get("destination_miles") or 0) - pts  # bonus que caiu de fato (Livelo -> LATAM e 1:1)
    vezes = {}
    for t in transferencias:  # qualquer origem: so 1 transferencia COM bonus por conta no mes
        m = (t.get("transfer_date") or "")[:7]
        if m in out and not t.get("is_draft") and _n(t.get("bonus_percentage")) > 0 and (por_id.get(t.get("destination_account_id")) or {}).get("program") == "LATAM Pass":
            vezes[(m, t["destination_account_id"])] = vezes.get((m, t["destination_account_id"]), 0) + 1
    for m in out:
        out[m]["contas_com_2_ou_mais_transf"] = sorted(
            (por_id[c].get("name") or "").strip() for (mm, c), n in vezes.items() if mm == m and n > 1)
    for (m, _), (pts, bonus) in por_conta_mes.items():
        b = out[m]
        b["contas_transf"] += 1
        b["pontos_acima_de_100k_por_conta"] += max(0, pts - tc.LOTE)
        b["bonus_perdido"] += int(max(0, min(pts * tc.BONUS, tc.TETO_BONUS) - bonus))
        if bonus >= pts * 0.25:  # mes com clube: 1/3 do ciclo (mensalidade + multa) por mes
            b["custo_clube_estimado"] += tc.CUSTO_CICLO / tc.MESES_CICLO

    for e in emissoes:
        m = (e.get("emission_date") or "")[:7]
        if m not in out or e.get("refund_status") or (e.get("localizador") or "").startswith("DRAFT_"):
            continue
        if (por_id.get(e.get("miles_account_id")) or {}).get("program") != "LATAM Pass":
            continue
        b = out[m]
        b["vendas"] += 1
        b["milhas_vendidas"] += int(e.get("miles_quantity") or 0)
        b["receita"] += _n(e.get("sale_value"))
        b["lucro"] += _n(e.get("profit"))
        b["custo_milhas"] += _n(e.get("miles_cost"))

    for b in out.values():
        mil = b["milhas_recebidas"] / 1000
        b["bonus_medio_pct"] = round((b["milhas_recebidas"] / b["pontos"] - 1) * 100, 1) if b["pontos"] else None
        b["cpm_livelo"] = round(b["custo_pontos"] / (b["pontos"] / 1000), 2) if b["pontos"] else None
        b["cpm_chegou_latam"] = round((b["custo_pontos"] + b["custo_clube_estimado"]) / mil, 2) if mil else None
        # sem clube a Livelo vira LATAM 1:1: a diferenca de CPM e o que o turbo economizou
        b["economia_turbo"] = round(b["milhas_recebidas"] / 1000 * (b["cpm_livelo"] - b["cpm_chegou_latam"]), 2) \
            if mil else 0.0
        vm = b["milhas_vendidas"] / 1000
        b["venda_por_milheiro"] = round(b["receita"] / vm, 2) if vm else None
        b["custo_por_milheiro_vendido"] = round(b["custo_milhas"] / vm, 2) if vm else None
        b["margem_por_milheiro"] = round((b["receita"] - b["custo_milhas"]) / vm, 2) if vm else None
        for k in ("valor_compra", "custo_pontos", "custo_clube_estimado", "receita", "lucro", "custo_milhas"):
            b[k] = round(b[k], 2)
    return out


def estado_atual(turbo, venda_mil):
    """Resumo da aba Clubes hoje + lucro possivel do proximo ciclo (venda recente - CPM final)."""
    an = [(t, t.get("analise") or {}) for t in turbo if (t.get("analise") or {}).get("acao")]
    por_acao = {}
    for _, a in an:
        por_acao[a["acao"]] = por_acao.get(a["acao"], 0) + 1
    assinar = [(t, a) for t, a in an if a["acao"].startswith("assinar")]

    def lucro(a):
        return round((venda_mil - a["cpm_final"]) * a["milhas_plano"] / 1000, 2) if venda_mil else None

    return {
        "decisoes": por_acao,
        "clubes_ativos": sum(1 for t, _ in an if t.get("clube_ativo")),
        "clubes_pagando_mes_cheio": [t["titular"] for t, a in an if "mensalidade cheia" in (a.get("motivo") or "")],
        "cpfs_sobrando": sum(max(0, a.get("cpf_sobra") or 0) for _, a in an),
        "saldo_latam_total": sum(t.get("saldo_latam") or 0 for t, _ in an),
        "saldo_livelo_total": sum(t.get("saldo_livelo") or 0 for t, _ in an),
        "mi_por_cpf": next((a["ref"]["mi_por_cpf"] for _, a in an if a.get("ref")), None),
        "cpm_livelo_recente": next((a["ref"]["cpm_livelo"] for _, a in an if a.get("ref")), None),
        "avisos": ["%s: %s" % (t["titular"], x) for t, a in an for x in a.get("avisos") or []],
        "para_assinar": [{"titular": t["titular"], "meses": a["meses"], "cpm_final": a["cpm_final"],
                          "pontos_comprar": a["pontos_comprar"], "cpf_sobra": a["cpf_sobra"],
                          "lucro_estimado": lucro(a)} for t, a in assinar],
        "lucro_possivel_proximo_ciclo": round(sum(lucro(a) or 0 for _, a in assinar), 2),
        "pausadas": [{"titular": t["titular"], "motivo": a.get("motivo"), "volta_em": a.get("volta_em")}
                     for t, a in an if a["acao"] == "pausar"],
    }


ESTRATEGIA = """Você é o analista da estratégia de clube da LF Viagens (agência que vende passagens LATAM emitidas com milhas).
A estratégia: 3 meses de transferência pagando 1 mensalidade. Assinar o Clube LATAM Pass Max (R$ 356,80) no dia 26 e transferir 100 mil
pontos Livelo → LATAM com 30% de bônus (teto de 30 mil milhas de bônus por mês civil) no mês da adesão; transferir de novo no mês seguinte
e cancelar o CARTÃO antes da 2ª cobrança (dia 26); a cobrança falha, a LATAM tenta por 12 dias e cancela o clube no 13º dia, e a 3ª
transferência é feita nos dias 1–6 do mês seguinte, dentro dessa tolerância. Depois quita a multa de fidelidade (R$ 71,36) e reassina no dia
26 do mês seguinte, então todo mês civil tem uma transferência com bônus. O ciclo custa R$ 428,16 e rende 400 mil milhas (3×130 mil + 10 mil
do clube). O 3º mês é o único incerto: o regulamento novo deixa pausar o benefício com a cobrança pendente — acompanhe se ele está caindo. Cada conta LATAM só emite para 25 CPFs
em 12 meses móveis; o sistema só manda assinar onde os CPFs livres comportam o saldo atual mais o ciclo.

Pontos que importam: bônus perdido (transferência acima de 100 mil no mês ou abaixo de 30%), clube pago sem transferir, clube passando do
ciclo (mensalidade cheia), estoque de milhas parado ocupando CPFs, CPM que chega na LATAM contra o preço de venda por milheiro, compra de
pontos Livelo cara, contas pausadas por falta de CPF.

Como ler os DADOS: bonus_perdido usa as milhas que caíram de fato (milhas − pontos), então pontos_acima_de_100k_por_conta só é
problema quando bonus_perdido sobe junto. lucro e margem_por_milheiro vêm das vendas lançadas na Volly (lucro já desconta taxas e
comissões; a margem por milheiro não). hoje.para_assinar é a lista do sistema para o próximo dia 26. Regra da casa: no máximo 1 transferência com bônus do clube por conta por mês (sem clube não há bônus e não conta);
contas_com_2_ou_mais_transf lista quem quebrou a regra — sempre aponte.

Regras da resposta: português do Brasil, direto, sem jargão. Use só os números dos DADOS (os de clube e economia são estimativas;
diga quando for estimativa). Se os dados mostram bônus menor no 3º mês do ciclo, aponte. Cite contas pelo nome quando ajudar. Não invente regra de programa. Se um mês não tem dado, diga."""

SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["resumo", "nota", "funcionou", "melhorar", "riscos", "acoes", "lucro"],
    "properties": {
        "resumo": {"type": "string", "description": "2 a 4 frases sobre como foi o mês e a tendência"},
        "nota": {"type": "integer", "description": "0 a 10, quão bem a estratégia rendeu no mês"},
        "funcionou": {"type": "array", "items": {"type": "string"}},
        "melhorar": {"type": "array", "items": {"type": "string"}},
        "riscos": {"type": "array", "items": {"type": "string"}},
        "acoes": {"type": "array", "items": {"type": "string"}, "description": "o que fazer neste mês, em ordem"},
        "lucro": {"type": "string", "description": "lucro do mês e o possível no próximo ciclo, com os números"},
    },
}


def revisar(dados):
    corpo = json.dumps({
        "model": os.environ.get("OPENAI_MODEL_REVISAO") or os.environ.get("OPENAI_MODEL_GESTOR")
        or os.environ.get("OPENAI_MODEL") or "gpt-6-luna",
        "messages": [{"role": "system", "content": ESTRATEGIA},
                     {"role": "user", "content": "Revise o mês %s.\n\nDADOS:\n%s" % (
                         dados["mes"], json.dumps(dados, ensure_ascii=False))}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "revisao", "strict": True, "schema": SCHEMA}},
    }).encode()
    req = urllib.request.Request("https://api.openai.com/v1/chat/completions", data=corpo,
                                 headers={"Authorization": "Bearer " + config.openai_key,
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=420) as r:
        return json.loads(json.loads(r.read().decode())["choices"][0]["message"]["content"])


def _reais(v):
    return ("R$ %s" % f"{v:,.2f}").replace(",", "X").replace(".", ",").replace("X", ".")


def mensagem(dados, rev, falha=None):
    m = dados["mes"]
    b = dados["meses"][m]
    e = html.escape
    linhas = ["<b>Revisão do Clube LATAM — %s/%s</b>" % (NOME_MES[int(m[5:7]) - 1], m[:4])]
    linhas.append("%s pts transferidos → %s milhas · CPM na LATAM %s · margem %s/milheiro vendido" % (
        f"{b['pontos']:,}".replace(",", "."), f"{b['milhas_recebidas']:,}".replace(",", "."),
        b["cpm_chegou_latam"] or "—", b["margem_por_milheiro"] or "—"))
    if not rev:
        linhas.append("⚠️ A IA não escreveu a revisão: %s. Só os números foram gravados no painel." % e(str(falha)[:200]))
        return "\n".join(linhas)
    linhas += ["Nota %d/10. %s" % (rev["nota"], e(rev["resumo"])), ""]
    for titulo, chave in (("✅ Funcionou", "funcionou"), ("🔧 Melhorar", "melhorar"),
                          ("⚠️ Riscos", "riscos"), ("➡️ Fazer este mês", "acoes")):
        if rev[chave]:
            linhas.append("<b>%s</b>" % titulo)
            linhas += ["• " + e(x) for x in rev[chave]]
    linhas += ["", "💰 " + e(rev["lucro"])]
    return "\n".join(linhas)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mes", help="AAAA-MM (padrão: mês passado)")
    ap.add_argument("--plano", action="store_true", help="só imprime, não grava nem envia")
    args = ap.parse_args()
    hoje = datetime.datetime.now(BRT).date()
    mes = args.mes or (hoje.replace(day=1) - datetime.timedelta(days=1)).isoformat()[:7]
    meses = _meses_ate(mes, MESES)
    inicio = meses[0] + "-01"

    v = Volly()
    contas = v.milhas_contas()
    por_mes = metricas_mes(contas, v.milhas_transferencias(inicio), v.emissoes(inicio), meses)
    turbo = supabase_rest.select(config.supabase_web_url, config.supabase_web_service_key, "turbo",
                                 {"select": "titular,clube_ativo,saldo_latam,saldo_livelo,analise", "limit": 5000})
    vendidos = [b for b in por_mes.values() if b["milhas_vendidas"]][-3:]
    venda_mil = round(sum(b["receita"] for b in vendidos) / sum(b["milhas_vendidas"] for b in vendidos) * 1000, 2) \
        if vendidos else None
    dados = {"mes": mes, "meses": por_mes, "venda_por_milheiro_3m": venda_mil, "hoje": estado_atual(turbo, venda_mil)}

    rev = falha = None
    try:
        if not config.openai_key:
            raise RuntimeError("OPENAI_API_KEY vazia")
        rev = revisar(dados)
    except Exception as ex:  # sem IA ainda grava os numeros; o erro sobe no fim
        falha = ex
    texto = mensagem(dados, rev, falha)
    print(texto)
    if args.plano:
        print(json.dumps(dados, ensure_ascii=False, indent=1)[:4000])
        return
    linha = {"mes": mes, "gerado_em": datetime.datetime.now(datetime.timezone.utc).isoformat(), "metricas": dados}
    if rev:  # sem a coluna, o upsert preserva o texto que o mes ja tinha
        linha["revisao"] = rev
    supabase_rest.upsert(config.supabase_web_url, config.supabase_web_service_key, "clube_revisoes", [linha], "mes")
    ok, erro = alertas.enviar_telegram(config.telegram_token, config.telegram_chat, texto)
    if not ok:
        print("Telegram:", erro)
    if falha:  # rodada vermelha no Actions
        raise falha


if __name__ == "__main__":
    main()
