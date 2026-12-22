"""Regras dos clubes Livelo/Smiles. Uso: python3 testes/test_clubes_regras.py"""
import datetime
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import clubes_regras as r

hoje = datetime.date(2026, 12, 22)


def livelo(custo, pts, saldo=0, ativo=True):
    return {"id": "V", "club_active": ativo, "club_monthly_cost": custo, "club_points_monthly": pts, "balance": saldo}


acao = lambda conta, demanda=0, bonus=None: (r.decidir_livelo(conta, demanda, bonus, 31.0) or (None,))[0]
assert acao(livelo(49.9, 1000)) == "cancelar"                       # sem CPF e ponto caro
assert acao(livelo(49.9, 1000), demanda=200_000) == "manter"        # precisa comprar
assert acao(livelo(210, 5000, saldo=120_000), demanda=100_000) == "cancelar"  # ja tem os pontos
assert acao(livelo(42.65, 2083)) == "manter"                        # plano antigo barato
assert acao(livelo(42.65, 2083, saldo=150_000)) == "decidir"        # ... com ponto acumulando
assert acao(livelo(759.9, 28333, saldo=28_900), demanda=29_000) == "decidir"   # plano grande sem destino
assert acao(livelo(759.9, 28333, saldo=57_000), demanda=300_000) == "manter"
assert acao(livelo(210, 5000), bonus=(33_334, 4)) == "manter"       # bonus de adesao por cair
assert acao(livelo(210, 5000), bonus=(1_000, 4)) == "cancelar"      # bonus nao paga a mensalidade
assert acao(livelo(None, None, ativo=False), demanda=200_000) == "assinar"
assert acao(livelo(None, None, ativo=False)) is None

smiles = {"id": "S", "club_active": True, "balance": 4000, "club_due_day": 21,
          "club_member_since": "2026-07-21", "club_monthly_cost": 43.7}
assert r.decidir_smiles(smiles, 0)[0] == "cancelar"
assert r.decidir_smiles(smiles, 100_000)[0] == "manter"
assert r.decidir_smiles(dict(smiles, balance=60_000), 0)[0] == "manter"
assert r.decidir_smiles(dict(smiles, club_active=False), 0) is None
assert r.decidir_smiles(dict(smiles, club_active=False), 100_000)[0] == "assinar"

# carencia de 6 meses termina em 21/01: vespera da cobranca
assert r.prazo_cancelar(smiles, hoje, 6) == "2027-01-20"
assert r.prazo_cancelar(smiles, hoje) == "2027-01-20"  # cobranca de 21/12 ja passou
assert r.prazo_cancelar(dict(smiles, club_due_day=23), hoje) == "2026-12-22"  # cobra amanha: o prazo e hoje
assert r.prazo_cancelar(dict(smiles, club_due_day=None), hoje) is None

assert r.bonus_futuros([{"account_id": "V", "miles_quantity": 1083}] * 3) == {"V": (3249, 3)}
assert r.capacidade_latam({"cpf_sobra": -2, "mi_por_cpf": 38_000}) == 0
assert r.capacidade_latam({"cpf_sobra": 4, "mi_por_cpf": 39_000}) == 120_000
assert r.capacidade_latam({"cpf_sobra": 50, "mi_por_cpf": 38_000}) == 300_000

# fim a fim: conta sem CPF na LATAM, clube caro -> tarefa de cancelamento com prazo
contas = [{"id": "L", "name": "Ana", "program": "LATAM Pass"},
          dict(livelo(49.9, 1000), name="ANA", program="Livelo", club_due_day=8)]
linhas = [{"conta_id": "L", "analise": {"cpf_sobra": 0, "mi_por_cpf": 38_000, "tarefas": []}}]
resumo = r.decidir(linhas, contas, [], [], {"cpm_livelo": 31.0}, hoje)
assert resumo == {"cancelar": 1, "economia_mes": 49.9}
t = linhas[0]["analise"]["tarefas"]
assert [(x["acao"], x["prazo"]) for x in t] == [("livelo_cancelar", "2027-01-07")]
print("ok")
