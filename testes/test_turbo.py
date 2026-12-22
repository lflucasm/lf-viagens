"""Teste rapido do espelho do Turbo (dados sinteticos). Uso: python3 testes/test_turbo.py"""
import datetime
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import turbo_cloud as t

hoje = datetime.date(2026, 11, 20)
contas = [
    {"id": "L1", "name": "Ana Souza ", "program": "LATAM Pass", "club_active": True, "balance": 1000,
     "cpf_used": 5, "cpf_limit": None, "club_monthly_cost": 356.8, "club_points_monthly": 10000,
     "club_due_day": 25},
    {"id": "V1", "name": "ANA SOUZA", "program": "Livelo", "balance": 120000, "cpm": 30.5, "club_active": True},
    {"id": "L2", "name": "Bia", "program": "LATAM Pass", "club_active": False},  # sem clube nem transf.: fora
    {"id": "S1", "name": "Ana Souza", "program": "Smiles"},
]
trans = [
    {"source_account_id": "V1", "destination_account_id": "L1", "transfer_date": "2026-10-03",
     "source_total_points": 100000, "destination_miles": 130000, "bonus_percentage": 30},
    {"source_account_id": "V1", "destination_account_id": "L1", "transfer_date": "2026-11-03",
     "source_total_points": 100000, "destination_miles": 130000, "bonus_percentage": 30},
    {"source_account_id": "V1", "destination_account_id": "L1", "transfer_date": "2026-11-04", "is_draft": True},
    {"source_account_id": "S1", "destination_account_id": "L1", "transfer_date": "2026-11-05"},  # nao e Livelo
    {"source_account_id": "V1", "destination_account_id": "L1", "transfer_date": "2026-09-05"},  # sem bonus, sem clube
]
emis = [
    {"miles_account_id": "L1", "emission_date": "2026-08-10",
     "passengers_data": {"flightGroups": [[{"name": "A"}, {"name": "B"}]]}},
    {"miles_account_id": "L1", "emission_date": "2026-08-10", "passengers_data": [{"name": "C"}]},
    {"miles_account_id": "L1", "emission_date": "2026-09-01", "passengers_data": [], "refund_status": "total"},
    {"miles_account_id": "L1", "emission_date": "2025-11-01", "passengers_data": [{"name": "D"}]},  # ja voltou
]
cpf_log = [  # aba de CPFs da Volly
    {"account_id": "L1", "status": "ativo", "release_date": "2027-08-10"},
    {"account_id": "L1", "status": "ativo", "release_date": "2027-08-10"},
    {"account_id": "L1", "status": "ativo", "release_date": "2026-11-01"},  # vencido e ainda ativo: volta hoje
    {"account_id": "L1", "status": "liberado", "release_date": "2026-10-01"},
    {"account_id": "S1", "status": "ativo", "release_date": "2027-01-01"},
]
lib = t.liberacoes(cpf_log, hoje)
assert lib["L1"] == [{"data": "2026-11-20", "qtd": 1}, {"data": "2027-08-10", "qtd": 2}]
linhas = t.montar(contas, trans, emis, hoje, lib)
assert [l["conta_id"] for l in linhas] == ["L1"]  # Bia: sem clube, sem transf. e sem status ativa
l = linhas[0]
assert l["titular"] == "Ana Souza" and l["saldo_livelo"] == 120000 and l["livelo_conta_id"] == "V1"
assert l["cpf_limite"] == 25
assert [x["data"] for x in l["transferencias"]] == ["2026-11-03", "2026-10-03", "2026-09-05"]
assert l["liberacoes"] == lib["L1"] and l["pax_12m"] == 4
assert l["meses_transferidos"] == ["2026-10", "2026-11"]  # sem bonus (set) nao gasta o mes
# clube ativo: transferencia depois da adesao gasta o mes mesmo sem bonus lancado; antes dela nao
com_clube = [dict(contas[0], club_member_since="2026-09-05")] + contas[1:]
assert "2026-09" in t.montar(com_clube, trans, emis, hoje, lib)[0]["meses_transferidos"]
com_clube[0]["club_member_since"] = "2026-09-06"
assert "2026-09" not in t.montar(com_clube, trans, emis, hoje, lib)[0]["meses_transferidos"]

cs = [
    {"id": "L1", "name": "Ana ", "program": "LATAM Pass", "balance": 50000, "cpf_used": 5, "cpf_limit": None},
    {"id": "S1", "name": "Ana", "program": "Smiles", "balance": 0, "cpf_used": 3, "cpf_limit": 25},
    {"id": "S2", "name": "Bia", "program": "Smiles", "balance": 9000, "cpf_used": 0},
    {"id": "V1", "name": "Ana", "program": "Livelo", "balance": 1},
]
ce = {x["conta_id"]: x for x in t.montar_contas(cs, lib)}
assert set(ce) == {"L1", "S1", "S2"}  # so LATAM e Smiles, inclusive zeradas
assert ce["L1"]["cpf_limite"] == 25 and ce["L1"]["liberacoes"] == lib["L1"]
assert ce["S1"]["liberacoes"] == [{"data": "2027-01-01", "qtd": 1}] and ce["S2"]["liberacoes"] == []

# ---- motor de decisao do ciclo (assina dia 25, transfere 2 meses, cancela antes da 2a cobranca)
assert t.MILHAS_CICLO == 400_000 and t.CUSTO_CICLO == 428.16 and t.DIA_ASSINAR == 26
assert t.proxima_cobranca(31, datetime.date(2027, 2, 10)) == datetime.date(2027, 2, 28)
assert t.uso(emis, hoje) == {"pax_12m": 4, "milhas_12m": 0, "pax_90d": 0}
assert t.referencias([], {"pax_12m": 4, "milhas_12m": 150_000})["mi_por_cpf"] == 37_500
assert t.referencias([], {"pax_12m": 0, "milhas_12m": 0})["mi_por_cpf"] == 37_000
ref = {"mi_por_cpf": 30_000, "cpm_livelo": 30.0}
dez = datetime.date(2026, 12, 20)
base = {"conta_id": "X", "titular": "X", "cpf_limite": 25, "liberacoes": [], "transferencias": [],
        "saldo_livelo": 0, "pax_12m": 0, "milhas_12m": 0, "pax_90d": 0}

def conta(**kw):
    return dict(base, **kw)

# 30k/CPF: 1 mes pede 5 CPFs, 2 meses 9, o ciclo de 3 pede 14
a = t.analisar(conta(cpf_usados=5, saldo_latam=60_000), ref, dez)  # 20 livres - 2 do estoque = 18
assert (a["acao"], a["prazo"], a["cpf_sobra"], a["cpf_ciclo"], a["meses"]) == ("assinar", "2026-12-26", 18, 14, 3)
assert a["pontos_comprar"] == 300_000 and "dez, jan e fev, pagando só 1 mensalidade" in a["tarefas"][0]["texto"]
# CPM: Livelo propria a 20 so cobre 100k, o resto sai pelo preco de compra (30)
a = t.analisar(conta(cpf_usados=5, saldo_latam=0, saldo_livelo=100_000, cpm_livelo=20), ref, dez)
assert a["cpm_final"] == round((100_000 * 20 / 1000 + 200_000 * 30 / 1000 + 428.16) / 400, 2)
assert t.analisar(conta(cpf_usados=10, saldo_latam=60_000), ref, dez)["acao"] == "assinar_2meses"  # sobram 13
a = t.analisar(conta(cpf_usados=15, saldo_latam=150_000), ref, dez)  # sobram 5
assert a["acao"] == "assinar_1mes" and "transferir 100.000 em dez (" in a["tarefas"][0]["texto"]
# bonus do mes ja usado (3o mes do ciclo anterior): reassina so no dia 26 do mes seguinte
a = t.analisar(conta(cpf_usados=5, saldo_latam=0, membro_desde="2026-09-26", meses_transferidos=["2026-12"]), ref, dez)
assert a["prazo"] == "2027-01-26" and "jan, fev e mar" in a["tarefas"][0]["texto"] and "multa" in a["tarefas"][0]["texto"]
p = t.analisar(conta(cpf_usados=20, saldo_latam=60_000, liberacoes=[
    {"data": "2027-08-01", "qtd": 3}, {"data": "2027-09-01", "qtd": 4}, {"data": "2027-10-01", "qtd": 4}]), ref, dez)
assert p["acao"] == "pausar" and p["volta_em"] == "2027-10-01"  # 5-2+3+4+4 = 14
assert t.analisar(conta(cpf_usados=25, saldo_latam=0), ref, dez)["motivo"] == "sem CPF livre agora"
# sempre a media geral das vendas, mesmo com historico proprio
assert t.analisar(conta(cpf_usados=0, saldo_latam=0, pax_12m=5, milhas_12m=250_000), ref, dez)["mi_por_cpf"] == 30_000

ativo = dict(clube_ativo=True, cpf_usados=5, saldo_latam=0, dia_venc=26, saldo_livelo=40_000)
tar = lambda a: [(x["acao"], x["prazo"]) for x in a["tarefas"]]
# assinou 26/12: dez ate 31/12, jan e cancelar cartao ate 25/01, fev no dia 1 (tolerancia ate 06/02), encerra 07/02
a = t.analisar(conta(membro_desde="2026-12-26", **ativo), ref, datetime.date(2026, 12, 27))
assert tar(a) == [("transferir", "2026-12-31"), ("transferir", "2027-01-25"), ("cancelar", "2027-01-25"),
                  ("transferir", "2027-02-01"), ("encerrar", "2027-02-07")]
assert "faltam 60.000" in a["tarefas"][0]["texto"] and "até 06/02" in a["tarefas"][3]["texto"] and a["avisos"] == []
# 3 de fevereiro com dez e jan feitos: so o 3o mes e o encerramento
a = t.analisar(conta(membro_desde="2026-12-26", meses_transferidos=["2026-12", "2027-01"], **ativo),
               ref, datetime.date(2027, 2, 3))
assert tar(a) == [("transferir", "2027-02-01"), ("encerrar", "2027-02-07")] and "3º mês do ciclo de 3" in a["motivo"]
# ciclo antigo ainda ativo na Volly: aviso de mensalidade cheia
a = t.analisar(conta(membro_desde="2026-09-26", **ativo), ref, dez)
assert a["tarefas"] == [] and a["acao"] == "aguardar" and "mensalidade cheia" in a["motivo"] and "terminou em 07/11" in a["avisos"][0]
# dia de vencimento longe do dia da adesao vira aviso de cadastro
assert t.analisar(conta(membro_desde="2026-12-10", **ativo), ref, dez)["avisos"][0].startswith("confira")
# adesao e vencimento diferentes: o prazo segue o dia da adesao (assinou 22, vencimento 25)
a = t.analisar(conta(membro_desde="2026-11-22", **dict(ativo, dia_venc=25)), ref, datetime.date(2026, 12, 1))
assert ("cancelar", "2026-12-21") in tar(a) and "o prazo usa o dia da adesão" in a["avisos"][0]
# CPFs so pra 2 transferencias: pula o 3o mes
a = t.analisar(conta(membro_desde="2026-12-26", **dict(ativo, cpf_usados=15)), ref, datetime.date(2026, 12, 27))
assert [x[0] for x in tar(a)].count("transferir") == 2 and "02/2027: pule" in a["avisos"][0]
# so 1 transferencia com bonus por mes, de qualquer origem: bonus ja usado em dez bloqueia assinar em dez
a = t.analisar(conta(cpf_usados=5, saldo_latam=0, meses_transferidos=["2026-12"]), ref, dez)
assert a["prazo"] == "2027-01-26"
# clube ativo: mes que ja teve transferencia (de outra origem) nao ganha tarefa
a = t.analisar(conta(membro_desde="2026-12-26", meses_transferidos=["2027-01"], **ativo), ref, datetime.date(2027, 1, 3))
assert [x for x in tar(a) if x[0] == "transferir"] == [("transferir", "2027-02-01")]
# assinou num mes cujo bonus ja foi usado no ciclo anterior: avisa que o 1o mes fica sem bonus
a = t.analisar(conta(membro_desde="2027-01-26", meses_transferidos=["2027-01"], transferencias=[{"data": "2027-01-02"}], **ativo),
               ref, datetime.date(2027, 1, 27))
assert "já teve transferência com bônus" in a["avisos"][0] and "2027-01-31" not in [x[1] for x in tar(a)]
# vencimento no comeco do mes: a tolerancia nao chega no mes seguinte
a = t.analisar(conta(membro_desde="2026-12-05", **dict(ativo, dia_venc=5)), ref, datetime.date(2026, 12, 6))
assert "sem 3º mês" in a["avisos"][0]

# aviso do Telegram: so prazo ate 2 dias e so uma vez por chave
ls = [dict(conta(), titular="Ana", conta_id="A", analise={"tarefas": [
          {"acao": "cancelar", "prazo": "2026-12-22", "texto": "cancelar"},
          {"acao": "transferir", "prazo": "2027-01-24", "texto": "longe"}]}),
      dict(conta(), titular="Bia", conta_id="B", avisado="assinar:2026-12-21",
           analise={"tarefas": [{"acao": "assinar", "prazo": "2026-12-21", "texto": "assinar"}]})]
texto, chaves = t.aviso(ls, dez)
assert chaves == {"A": ["cancelar:2026-12-22"]} and "Ana" in texto and "longe" not in texto and "Bia" not in texto
assert t.aviso(ls[1:], dez) == (None, {})
# o que vai pro banco so tem coluna que existe (coluna a mais = PostgREST recusa a gravacao inteira)
class VollyFalsa:
    milhas_contas = lambda self: contas
    milhas_bonus_futuros = lambda self, hoje: []
    milhas_transferencias = lambda self, inicio: trans
    emissoes_passageiros = lambda self, inicio: emis
    cpf_usage_log = lambda self: []


gravado = {}
t.supabase_rest.select = lambda *a: []
t.supabase_rest.upsert = lambda url, chave, tabela, linhas, conflito: gravado.update({tabela: linhas})
t.sincronizar(VollyFalsa(), "u", "k", hoje=hoje)
colunas = set("""conta_id titular status clube_ativo custo_mensal milhas_mes dia_venc saldo_latam cpm_latam
    livelo_conta_id saldo_livelo cpm_livelo livelo_clube_ativo livelo_custo_mensal livelo_pontos_mes cpf_usados
    cpf_limite liberacoes transferencias atualizado_em membro_desde pax_12m milhas_12m pax_90d analise avisado""".split())
assert gravado["turbo"] and set(gravado["turbo"][0]) <= colunas, set(gravado["turbo"][0]) - colunas
print("ok")
