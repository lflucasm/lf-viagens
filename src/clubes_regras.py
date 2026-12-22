"""Gestao dos clubes Livelo e Smiles: manter, cancelar, assinar ou decidir, por titular.

Roda junto do turbo (turbo_cloud.sincronizar), depois da analise LATAM, e grava
em turbo.analise["clubes"]. O clube so vale enquanto serve pra alguma coisa:

- Livelo: comprar ponto com desconto (CPF sobrando na LATAM ou transferencia pra
  Smiles), bonus de adesao ainda por cair, ou plano antigo cujo ponto sai mais
  barato que comprar (nao da pra recontratar: os planos mudaram em 01/10/2026).
- Smiles: 80% de bonus na transferencia (40% sem clube) e tarifa Clube na emissao.

Cancelamento vira tarefa (com prazo na vespera da cobranca) e sai no mesmo aviso
do Telegram. So LE da Volly; quem cancela e uma pessoa.
"""

import datetime
import math

import turbo_cloud as tc

BONUS_LATAM = 1.0 + tc.BONUS
BONUS_SMILES = 1.8              # 80% com Clube Smiles ativo antes de transferir (sem: 40%)
COMPRA_MIN = 30_000             # abaixo disso nao vale pagar mensalidade so pelo desconto
SALDO_PARADO = tc.LOTE          # plano antigo barato: acima disso os pontos estao sem destino
PLANO_GRANDE = 200.0            # mensalidade a partir da qual acumular sem destino vira decisao
SALDO_SMILES_MIN = 20_000       # saldo que justifica o clube pela tarifa na emissao
CARENCIA_SMILES_MESES = 6       # fidelidade do plano (promocional ou anual)
TETO_PTS_SMILES = 300_000       # por titular (bonus Smiles limitado a 300k milhas por CPF)
JANELA_DIAS = tc.HORIZONTE_DIAS

ORDEM = {"cancelar": 0, "decidir": 1, "assinar": 2, "manter": 3}


def _mil(n):
    return f"{int(n):,}".replace(",", ".")


def _reais(v):
    return ("R$ %.2f" % v).replace(".", ",")


def _dados_smiles(emissoes, ids, hoje):
    """Milhas Smiles emitidas pela agencia na janela."""
    corte = (hoje - datetime.timedelta(days=JANELA_DIAS)).isoformat()
    return sum(e.get("miles_quantity") or 0 for e in emissoes
               if e.get("miles_account_id") in ids and not e.get("refund_status")
               and e["emission_date"][:10] >= corte)


def capacidade_latam(a):
    """Pontos Livelo que ainda cabem nos CPFs LATAM do titular na janela (3 lotes no maximo)."""
    pts = max(0, a["cpf_sobra"]) * a["mi_por_cpf"] / BONUS_LATAM
    return int(min(tc.MESES_CICLO * tc.LOTE, pts) // 1000 * 1000)


def alocar_smiles(titulares, falta_milhas, hoje):
    """Distribui a falta de milhas Smiles da agencia entre poucos titulares:
    primeiro quem ja paga o Clube Smiles, depois quem nao tem CPF na LATAM,
    depois quem tem mais ponto Livelo parado. Devolve {conta_id LATAM: pontos}."""
    # Smiles zera os CPFs em 01/01: se a janela atravessa o ano, todo mundo volta a ter
    zera = (hoje + datetime.timedelta(days=JANELA_DIAS)).year > hoje.year
    pode = [t for t in titulares if t["smiles"] and t["livelo"] and
            (zera or (t["smiles"].get("cpf_used") or 0) < (t["smiles"].get("cpf_limit") or tc.LIMITE_CPF_PADRAO))
            and (t["smiles"].get("club_active") or t["livelo"].get("club_active")
                 or (t["livelo"].get("balance") or 0) >= COMPRA_MIN)]
    pode.sort(key=lambda t: (not t["smiles"].get("club_active"), t["latam_pts"] > 0,
                             -(t["livelo"].get("balance") or 0)))
    falta_pts, alocado = max(0, falta_milhas) / BONUS_SMILES, {}
    for t in pode:
        if falta_pts < COMPRA_MIN:
            break
        pts = int(min(TETO_PTS_SMILES, math.ceil(falta_pts / 1000) * 1000))
        alocado[t["linha"]["conta_id"]] = pts
        falta_pts -= pts
    return alocado


def decidir_livelo(conta, demanda, bonus, preco):
    """(acao, motivo) do Clube Livelo do titular, ou None se nao ha o que dizer.
    demanda = pontos a transferir na janela; bonus = (pontos, parcelas) ainda por cair."""
    saldo = conta.get("balance") or 0
    comprar = max(0, demanda - saldo)
    if not conta.get("club_active"):
        if comprar >= COMPRA_MIN:
            return "assinar", "assinar antes de comprar os %s pontos (o desconto é de assinante)" % _mil(comprar)
        return None
    custo = float(conta.get("club_monthly_cost") or 0)
    pts = conta.get("club_points_monthly") or 0
    if bonus and bonus[0] * preco / 1000 >= custo * bonus[1]:
        return "manter", "bônus de adesão: faltam %s pts em %d parcelas (%s), mais que as mensalidades (%s); " \
            "cancelar perde o resto" % (_mil(bonus[0]), bonus[1], _reais(bonus[0] * preco / 1000), _reais(custo * bonus[1]))
    if comprar >= COMPRA_MIN:
        return "manter", "precisa comprar %s pontos com desconto nos próximos %d dias" % (_mil(comprar), JANELA_DIAS)
    preco_clube = custo / pts * 1000 if custo and pts else None
    if preco_clube and preco_clube <= preco:
        texto = "plano antigo, ponto a %s/mil (comprar sai %s); cancelando, não volta" % (_reais(preco_clube), _reais(preco))
        # plano grande: a janela nao usa nem um mes de credito novo; pequeno: so com muito parado
        if (custo >= PLANO_GRANDE and demanda < saldo + pts) or saldo - demanda >= SALDO_PARADO:
            return "decidir", "só %s pontos com destino em %d dias, saldo %s e mais %s por mês — %s" % (
                _mil(demanda), JANELA_DIAS, _mil(saldo), _mil(pts), texto)
        return "manter", texto
    motivo = "já tem %s pontos para o que vai transferir" % _mil(saldo) if demanda >= COMPRA_MIN \
        else "sem CPF para transferir nos próximos %d dias" % JANELA_DIAS
    if preco_clube:
        motivo += "; o ponto do clube sai a %s/mil, mais caro que comprar" % _reais(preco_clube)
    return "cancelar", motivo


def decidir_smiles(conta, pts_alocados):
    """(acao, motivo) do Clube Smiles, ou None."""
    ativo = bool(conta.get("club_active"))
    if pts_alocados:
        extra = pts_alocados * (BONUS_SMILES - 1.4)
        return ("manter" if ativo else "assinar"), \
            "vai receber %s pontos Livelo: com clube 80%% em vez de 40%% (+%s milhas)" % (_mil(pts_alocados), _mil(extra))
    if not ativo:
        return None
    saldo = conta.get("balance") or 0
    if saldo >= SALDO_SMILES_MIN:
        return "manter", "tem %s milhas para emitir com tarifa Clube" % _mil(saldo)
    return "cancelar", "só %s milhas e nenhuma transferência prevista" % _mil(saldo)


def prazo_cancelar(conta, hoje, carencia_meses=0):
    """Vespera da primeira cobranca (depois de hoje e da carencia), ou None sem vencimento."""
    if not conta.get("club_due_day"):
        return None
    desde_de = hoje + datetime.timedelta(days=1)
    if carencia_meses and conta.get("club_member_since"):
        m = datetime.date.fromisoformat(conta["club_member_since"][:10])
        desde_de = max(desde_de, tc._dia(m.year, m.month + carencia_meses, m.day))
    cobra = tc.proxima_cobranca(conta["club_due_day"], desde_de)
    return (cobra - datetime.timedelta(days=1)).isoformat()


def bonus_futuros(lancamentos):
    """Lancamentos club_bonus com data futura -> {conta_id: (pontos, parcelas)}."""
    por = {}
    for x in lancamentos:
        pts, n = por.get(x["account_id"], (0, 0))
        por[x["account_id"]] = (pts + (x.get("miles_quantity") or 0), n + 1)
    return por


def decidir(linhas, contas, emissoes, lancamentos_futuros, ref, hoje):
    """Grava analise["clubes"] e as tarefas de cancelamento em cada linha do turbo."""
    bonus = bonus_futuros(lancamentos_futuros)
    por_id = {c["id"]: c for c in contas}
    titulares = []
    for linha in linhas:
        lat = por_id.get(linha["conta_id"]) or {}
        titulares.append({"linha": linha, "livelo": tc.conta_de(contas, "Livelo", lat),
                          "smiles": tc.conta_de(contas, "Smiles", lat),
                          "latam_pts": capacidade_latam(linha["analise"])})
    smiles = [c for c in contas if c.get("program") == "Smiles"]
    falta = _dados_smiles(emissoes, {c["id"] for c in smiles}, hoje) - sum(c.get("balance") or 0 for c in smiles)
    alocado = alocar_smiles(titulares, falta, hoje)
    preco = ref["cpm_livelo"]

    for t in titulares:
        a = t["linha"]["analise"]
        a["clubes"] = []
        pts_smiles = alocado.get(t["linha"]["conta_id"], 0)
        for programa, conta, decisao, carencia in (
                ("Livelo", t["livelo"], t["livelo"] and decidir_livelo(
                    t["livelo"], t["latam_pts"] + pts_smiles, bonus.get(t["livelo"]["id"]), preco), 0),
                ("Smiles", t["smiles"], t["smiles"] and decidir_smiles(t["smiles"], pts_smiles),
                 CARENCIA_SMILES_MESES)):
            if not decisao:
                continue
            acao, motivo = decisao
            ativo = bool(conta.get("club_active"))
            custo = float(conta.get("club_monthly_cost") or 0) if ativo else 0
            prazo = prazo_cancelar(conta, hoje, carencia) if ativo and acao in ("cancelar", "decidir") else None
            a["clubes"].append({"programa": programa, "ativo": ativo, "custo": custo,
                                "pontos_mes": conta.get("club_points_monthly") if ativo else None,
                                "saldo": conta.get("balance") or 0, "acao": acao, "motivo": motivo,
                                "prazo": prazo})
            if prazo:
                verbo = "cancelar o Clube" if acao == "cancelar" else "decidir se mantém o Clube"
                a["tarefas"].append({"acao": "%s_%s" % (programa.lower(), acao), "prazo": prazo,
                                     "texto": "%s %s (%s): %s" % (verbo, programa, _reais(custo), motivo)})
    return {"cancelar": sum(c["acao"] == "cancelar" for t in titulares for c in t["linha"]["analise"]["clubes"]),
            "economia_mes": round(sum(c["custo"] for t in titulares for c in t["linha"]["analise"]["clubes"]
                                      if c["acao"] == "cancelar"), 2)}
