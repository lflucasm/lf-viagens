"""Teste do comprarviagem + escolha do pagante nacional no monitor (dados sinteticos, sem rede).
Uso: python3 testes/test_comprarviagem.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import comprarviagem as cvm
import monitor_precos as mp

# voo da API -> formato do google_voos: 1 parada, espera 1h10 em CGH, porta a porta 5h20
lugar = lambda iata, h, m: {"iata": iata, "date": {"year": 2027, "month": 3, "day": 15}, "time": {"hour": h, "minute": m}}
bruto = {"key": "k1", "price": {"total": 532.91}, "journey": {
    "numberOfStops": 1, "marketingAirline": {"iata": "LA", "name": "LATAM AIRLINES "}, "fareClass": {"airlineFareFamily": "LIGHT"},
    "departure": lugar("BSB", 6, 45), "destination": lugar("SSA", 12, 5),
    "segments": [{"departure": lugar("BSB", 6, 45), "destination": lugar("CGH", 8, 30)},
                 {"departure": lugar("CGH", 9, 40), "destination": lugar("SSA", 12, 5)}]}}
v = cvm.voo(bruto)
assert (v["valor"], v["cia"], v["paradas"], v["saida"], v["duracao_min"], v["maior_conexao_min"], v["conexoes"], v["origem"]) == \
       (532.91, "LATAM", 1, "06:45", 320, 70, ["CGH"], "BSB"), v
assert cvm.descrever(v) == "LATAM 06:45 1 parada CGH (Light)"

# melhor(): ida e volta na mesma cia (1 reserva) x trechos separados so ida (pode misturar cias)
V = lambda chave, cia, valor, paradas=0: {"valor": valor, "cia": cia, "paradas": paradas, "saida": "10:00", "duracao_min": 120,
                                          "maior_conexao_min": 0, "conexoes": [], "origem": "AAA", "tarifa": None, "chave": chave}
class CV(cvm.ComprarViagem):
    def __init__(s, buscas, voltas, falha=()):
        super().__init__(); s.b, s.vt, s.falha = buscas, voltas, falha
    def _buscar(s, o, d, ida, volta):
        if (o, d, volta) in s.falha:
            raise OSError("rede")
        return "rt" if volta else "ow", s.b[(o, d, volta)]
    def _volta(s, k, chave, sem_margem=False):
        return s.vt[chave]
tudo = lambda x: True
buscas = {("AAA", "BBB", None): [V("i1", "LATAM", 530), V("i2", "Gol", 590)],
          ("BBB", "AAA", None): [V("v1", "LATAM", 650), V("v2", "Gol", 616)],
          ("AAA", "BBB", "2027-03-20"): [V("r1", "LATAM", 536), V("r2", "Gol", 554)]}
with CV(buscas, {"r1": [V("x", "LATAM", 649)], "r2": [V("y", "Gol", 561)]}) as cv:   # MCZ-FOR 18/12: Gol junto ganha
    o, ok = cv.melhor([("AAA", "BBB")], "2027-03-15", "2027-03-20", tudo)
    assert ok and o["junto"] and o["valor"] == 1115 and o["ida"]["cia"] == o["volta"]["cia"] == "Gol", o
with CV(buscas, {"r1": [V("x", "LATAM", 700)], "r2": [V("y", "Gol", 640)]}) as cv:   # separado misturando cias ganha
    o, ok = cv.melhor([("AAA", "BBB")], "2027-03-15", "2027-03-20", tudo)
    assert not o["junto"] and o["valor"] == 1146 and (o["ida"]["cia"], o["volta"]["cia"]) == ("LATAM", "Gol"), o
with CV(buscas, {"r1": [V("x", "LATAM", 610)], "r2": []}) as cv:                    # empate (1146 x 1146): fica a reserva unica
    assert cv.melhor([("AAA", "BBB")], "2027-03-15", "2027-03-20", tudo)[0]["junto"]
with CV(buscas, {}) as cv:                                                          # so ida; regra do cliente filtra
    o, ok = cv.melhor([("AAA", "BBB")], "2027-03-15", None, lambda x: x["cia"] == "Gol")
    assert o["valor"] == 590 and o["volta"] is None
with CV(buscas, {}, falha={("AAA", "BBB", None)}) as cv:                            # site fora: nao respondeu
    assert cv.melhor([("AAA", "BBB")], "2027-03-15", None, tudo) == (None, False)
with CV({("AAA", "BBB", None): [V("i1", "Gol", 590, paradas=3)]}, {}) as cv:        # respondeu, nada cabe
    assert cv.melhor([("AAA", "BBB")], "2027-03-15", None, lambda x: x["paradas"] < 2) == (None, True)
with CV({("AAA", "BBB", None): []}, {}) as cv:                                      # vazia: o Google confere
    assert cv.melhor([("AAA", "BBB")], "2027-03-15", None, tudo) == (None, False)

# monitor: nacional vai no comprarviagem; Google so se o site nao responder; internacional so Google
class GV:
    def __init__(s, voos): s.voos, s.chamadas = voos, 0
    def buscar(s, *a):
        s.chamadas += 1
        return s.voos
g = {"valor": 999.0, "cia": "G", "paradas": 0, "origem": None, "saida": "07:00", "duracao_min": 100, "maior_conexao_min": 0, "conexoes": []}
ped = lambda o, d: {"datas_google": [{"ida": "2099-03-15", "volta": "2099-03-20"}], "origens": [o], "destinos": [d],
                    "max_paradas": 1, "max_conexao_horas": 4, "max_duracao_horas": 10}
bus = {("BSB", "SSA", None): [V("i1", "LATAM", 530)], ("SSA", "BSB", None): [V("v1", "Gol", 400)],
       ("BSB", "SSA", "2099-03-20"): [V("r1", "LATAM", 520)]}
gv = GV([g])
with CV(bus, {"r1": [V("x", "LATAM", 420)]}) as cv:
    r, ok = mp.buscar_pagante(gv, ped("BSB", "SSA"), cv)
assert ok and gv.chamadas == 0 and r["fonte"] == "comprarviagem" and r["valor"] == 930 and r["cia"] == "LATAM + Gol", r
assert r["voo"].startswith("trechos separados (2 reservas): ida LATAM 10:00 direto R$ 530 · volta Gol"), r["voo"]
with CV(bus, {}, falha=set(bus)) as cv:
    r, ok = mp.buscar_pagante(gv, ped("BSB", "SSA"), cv)
assert gv.chamadas == 1 and r["fonte"] == "google" and r["valor"] == 999.0
gv = GV([g])
with CV(bus, {}) as cv:                                                             # internacional, site fora: Google
    r, _ = mp.buscar_pagante(gv, ped("GRU", "LIS"), cv)
assert gv.chamadas == 1 and r["fonte"] == "google"
bi = {("GRU", "LIS", None): [V("i1", "TAP", 2000)], ("LIS", "GRU", None): [V("v1", "TAP", 2500)],
      ("GRU", "LIS", "2099-03-20"): [V("r1", "TAP", 1900)]}
gv = GV([dict(g, valor=4500.0)])
with CV(bi, {"r1": [V("x", "TAP", 2200)]}) as cv:                                   # internacional: os dois buscam, fica o menor
    r, ok = mp.buscar_pagante(gv, ped("GRU", "LIS"), cv)
assert ok and gv.chamadas == 1 and r["fonte"] == "comprarviagem" and r["valor"] == 4100 and r["sem_margem"], r
gv = GV([dict(g, valor=3800.0)])
with CV(bi, {"r1": [V("x", "TAP", 2200)]}) as cv:                                   # low-cost mais barata no Google
    assert mp.buscar_pagante(gv, ped("GRU", "LIS"), cv)[0]["fonte"] == "google"
# sem margem: internacional usa o preco sem a margem do site
assert cvm.voo(dict(bruto, price={"total": 4626.62, "passengerPrices": [{"totalByType": 4159.33}]}), True)["valor"] == 4159.33
assert cvm.voo(dict(bruto, price={"total": 4626.62, "passengerPrices": [{"totalByType": 4159.33}]}))["valor"] == 4626.62

# mensagem: diz a fonte e o que o Google mostrou na conferencia do alerta
pg = {"valor": 930.0, "data": "2099-03-15", "volta": "2099-03-20", "voo": "X", "fonte": "comprarviagem"}
blo = lambda pg: "\n".join(mp._bloco({"ficha": {"cliente": "C"}, "achado": {"pagante": pg, "passageiros": 1}}, [], []))
assert "via comprarviagem" in blo(pg) and "Google" not in blo(pg) and "margem" not in blo(pg)
assert "via comprarviagem (sem a margem do site)" in blo(dict(pg, sem_margem=True))
assert "via comprarviagem · Google: R$ 955" in blo(dict(pg, google=955.0)) and "Google não respondeu" in blo(dict(pg, google=None))
print("ok")

# site no maximo a cada 2h por card; resumo sempre busca de novo; busca mudou = busca de novo
import datetime as dt
t = dt.datetime(2026, 12, 18, 10, 0, tzinfo=mp.ga.BRT)
pg2 = {"valor": 930.0, "fonte": "comprarviagem", "buscado_em": t.isoformat(timespec="minutes"), "busca": "B", "google": 950.0}
e2 = {"historico": [{"pagante": pg2}]}
r2 = mp.preco_recente(e2, "B", t + dt.timedelta(minutes=90), None)
assert r2["valor"] == 930.0 and "google" not in r2
assert mp.preco_recente(e2, "B", t + dt.timedelta(hours=2), None) is None
assert mp.preco_recente(e2, "B", t + dt.timedelta(minutes=30), "tarde") is None
assert mp.preco_recente(e2, "outra", t + dt.timedelta(minutes=30), None) is None
assert mp.preco_recente({"historico": [{"pagante": dict(pg2, fonte="google")}]}, "B", t, None) is None
assert mp.preco_recente({"historico": [{"pagante": None}]}, "B", t, None) is None and mp.preco_recente({}, "B", t, None) is None

# no site, no maximo 4 combinacoes por card: todas as datas no par principal primeiro
class Grava(CV):
    def antecipar(s, combos):
        s.combos = combos
pd = {"datas_google": [{"ida": "2099-03-1%d" % i, "volta": "2099-03-2%d" % i} for i in range(3)], "origens": ["MCZ", "REC"],
      "destinos": ["SCL"], "max_paradas": 1, "max_conexao_horas": 4, "max_duracao_horas": 30}
with Grava({}, {}, falha=set()) as cv:
    cv._buscar = lambda *a: (_ for _ in ()).throw(OSError("rede"))
    mp.buscar_pagante(GV([]), pd, cv)
assert [(o, i) for o, d, i, v in cv.combos] == [("MCZ", "2099-03-10"), ("MCZ", "2099-03-11"), ("MCZ", "2099-03-12"), ("REC", "2099-03-10")]
print("ok refresco")
