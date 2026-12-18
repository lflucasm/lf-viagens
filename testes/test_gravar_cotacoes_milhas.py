"""Teste rapido da ponte de milhas do Muse: trechos (milhas + milheiro por faixa). Uso: python3 testes/test_gravar_cotacoes_milhas.py"""
import copy
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import gravar_cotacoes_milhas as g

agora = dt.datetime.now(dt.timezone.utc)
base = {"card_hash": "998549e2", "status": "cotado", "programa": "smiles", "rota": {"origens": ["NAT"], "destinos": ["CGH"]},
        "datas": {"ida": "2027-04-21", "volta": "2027-04-25"}, "passageiros": 1,
        "milhas_pp": 57200, "taxa_pp": 112.51, "custo_rs_pp": 1084.91,
        "cotado_em": (agora - dt.timedelta(hours=1)).isoformat(), "expira_em": (agora + dt.timedelta(hours=11)).isoformat(),
        "trechos": [{"sentido": "ida", "origem": "NAT", "destino": "CGH", "milhas_pp": 28600, "milheiro": 17.0,
                     "milheiro_fonte": "faixa", "milheiro_janela": "24h", "nome": "fora da allowlist"},
                    {"sentido": "volta", "milhas_pp": 28600, "milheiro": 17.0, "milheiro_fonte": "faixa"}]}


def doc(**mudar):
    c = copy.deepcopy(base)
    c.update(mudar)
    return {"schema": 1, "cotacoes": [c]}


def falha(d, trecho_msg):
    try:
        g.validar(d)
    except SystemExit as e:
        assert trecho_msg in str(e), str(e)
        return
    raise AssertionError("devia recusar: " + trecho_msg)


ok = g.validar(doc())[0]
assert len(ok["trechos"]) == 2 and "nome" not in ok["trechos"][0]                 # campo fora da allowlist cai
sem = doc(); del sem["cotacoes"][0]["trechos"]
assert "trechos" not in g.validar(sem)[0]                                          # trechos e opcional
t = copy.deepcopy(base["trechos"]); t[1]["milhas_pp"] = 30000
falha(doc(trechos=t), "soma das milhas")
t = copy.deepcopy(base["trechos"]); t[0]["milheiro"] = 17.06
falha(doc(trechos=t), "passo de R$0,25")                                           # media misturada, nao e faixa
t = copy.deepcopy(base["trechos"]); t[0]["milheiro"] = 16.75
falha(doc(trechos=t), "!= custo_rs_pp")                                            # milheiro nao fecha com o custo
t = copy.deepcopy(base["trechos"]); t[0]["sentido"] = "conexao"
falha(doc(trechos=t), "sentido")
falha(doc(trechos=[]), "lista de 1 a 4")
t = copy.deepcopy(base["trechos"]); t[0]["milheiro_fonte"] = "chute"
falha(doc(trechos=t), "milheiro_fonte")
print("ok")
