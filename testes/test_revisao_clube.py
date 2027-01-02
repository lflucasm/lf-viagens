"""Teste rapido da revisao mensal do clube (dados sinteticos). Uso: python3 testes/test_revisao_clube.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import revisao_clube as r

assert r._meses_ate("2027-02", 4) == ["2026-11", "2026-12", "2027-01", "2027-02"]
contas = [{"id": "V", "program": "Livelo"}, {"id": "L", "program": "LATAM Pass"}, {"id": "S", "program": "Smiles"}]
T = lambda d, pts, mi, bonus, cpm=30: {"transfer_date": d, "source_account_id": "V", "destination_account_id": "L",
                                       "source_total_points": pts, "destination_miles": mi,
                                       "bonus_percentage": bonus, "source_cpm": cpm}
trans = [T("2026-11-03", 100_000, 130_000, 30), T("2026-11-20", 100_000, 100_000, 0),  # 2o lote no mes: sem bonus
         T("2026-12-02", 100_000, 130_000, 30), dict(T("2026-12-03", 1, 1, 0), is_draft=True),
         dict(T("2026-12-04", 50_000, 50_000, 0), destination_account_id="S")]  # nao e LATAM
emis = [{"emission_date": "2026-12-10", "miles_account_id": "L", "miles_quantity": 100_000, "sale_value": 3000,
         "profit": 400, "miles_cost": 2500},
        {"emission_date": "2026-12-11", "miles_account_id": "L", "miles_quantity": 9, "refund_status": "total"},
        {"emission_date": "2026-12-12", "miles_account_id": "S", "miles_quantity": 9}]
m = r.metricas_mes(contas, trans, emis, ["2026-11", "2026-12"])
n, d = m["2026-11"], m["2026-12"]
assert (n["transf"], n["contas_transf"], n["pontos_acima_de_100k_por_conta"], n["bonus_perdido"]) == (2, 1, 100_000, 0)
assert n["transf_sem_bonus_cheio"] == 1 and n["bonus_medio_pct"] == 15.0
assert m["2026-11"]["contas_com_2_ou_mais_transf"] == []  # a 2a foi sem bonus: nao quebra a regra
dupla = trans + [T("2026-11-25", 1_000, 1_300, 30)]
assert r.metricas_mes(contas, dupla, [], ["2026-11"])["2026-11"]["contas_com_2_ou_mais_transf"] == [""]
assert m["2026-12"]["contas_com_2_ou_mais_transf"] == []
assert (d["pontos"], d["milhas_recebidas"], d["custo_clube_estimado"]) == (100_000, 130_000, 142.72)
assert d["cpm_chegou_latam"] == round((3000 + 142.72) / 130, 2) and d["economia_turbo"] == round(130 * (30 - d["cpm_chegou_latam"]), 2)
assert (d["vendas"], d["venda_por_milheiro"], d["margem_por_milheiro"], d["lucro"]) == (1, 30.0, 5.0, 400.0)

turbo = [{"titular": "A", "clube_ativo": False, "saldo_latam": 0, "saldo_livelo": 0,
          "analise": {"acao": "assinar", "meses": 3, "milhas_plano": 400_000, "cpm_final": 25.0, "pontos_comprar": 1, "cpf_sobra": 20, "avisos": [],
                      "ref": {"mi_por_cpf": 37_000, "cpm_livelo": 30}}},
         {"titular": "B", "clube_ativo": True, "saldo_latam": 10, "saldo_livelo": 0,
          "analise": {"acao": "cancelar", "motivo": "clube ativo, 4º mês — está pagando mensalidade cheia", "cpf_sobra": -2}},
         {"titular": "C", "analise": {}}]
e = r.estado_atual(turbo, 30.0)
assert e["decisoes"] == {"assinar": 1, "cancelar": 1} and e["clubes_pagando_mes_cheio"] == ["B"]
assert e["lucro_possivel_proximo_ciclo"] == 2000.0 and e["cpfs_sobrando"] == 20  # (30-25) x 400
assert "Nota 7/10" in r.mensagem({"mes": "2026-12", "meses": m}, {"nota": 7, "resumo": "<ok>", "funcionou": ["x"],
                                  "melhorar": [], "riscos": [], "acoes": [], "lucro": "y"})

# main(): sem IA grava so os numeros (nao apaga o texto que ja existe), avisa no Telegram e termina em erro.
# Caso real: 01/01/2027, 2a rodada sem OPENAI_API_KEY gravou revisao nula por cima da boa.
TEXTO = {"nota": 7, "resumo": "bom", "funcionou": [], "melhorar": [], "riscos": [], "acoes": [], "lucro": "y"}


class VollyFalsa:
    milhas_contas = lambda self: contas
    milhas_transferencias = lambda self, inicio: trans
    emissoes = lambda self, inicio: emis


def rodar(chave, ia):
    gravado, enviado, erro = [], [], None
    r.Volly, r.revisar, r.config.openai_key = VollyFalsa, ia, chave
    r.supabase_rest.select = lambda *a: turbo
    r.supabase_rest.upsert = lambda url, key, tabela, linhas, conflito: gravado.extend(linhas)
    r.alertas.enviar_telegram = lambda token, chat, texto: (enviado.append(texto), (True, None))[1]
    sys.argv = ["revisao_clube.py", "--mes", "2026-12"]
    try:
        r.main()
    except Exception as ex:
        erro = ex
    return gravado[0], enviado[0], erro


def ia_fora(dados):
    raise OSError("HTTP Error 429: <limite>")


linha, aviso, erro = rodar("", lambda d: TEXTO)
assert "revisao" not in linha and linha["metricas"]["mes"] == "2026-12"
assert "OPENAI_API_KEY vazia" in aviso and isinstance(erro, RuntimeError)
linha, aviso, erro = rodar("chave", ia_fora)
assert "revisao" not in linha and "429: &lt;limite&gt;" in aviso and isinstance(erro, OSError)
linha, aviso, erro = rodar("chave", lambda d: TEXTO)
assert linha["revisao"] == TEXTO and "Nota 7/10" in aviso and erro is None
print("ok")
