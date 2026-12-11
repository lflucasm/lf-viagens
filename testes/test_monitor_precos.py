"""Teste rapido da regra de alerta do monitor de precos (dados sinteticos). Uso: python3 testes/test_monitor_precos.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import monitor_precos as mp

ficha = {"valor_enviado_por_pax": 1000.0}
pag = lambda v: {"pagante": {"valor": v}}

# alerta durante o dia: so queda brusca vs cotado (>= 10% ou >= R$ 250) e entrada no orcamento
est = lambda **al: {"historico": [], "alertado": dict(al)}
cmp_ = lambda v: dict(pag(v), comparavel=True)
e = est()
assert mp.avaliar(cmp_(800), ficha, e)[0].startswith("📉 *Queda brusca no pagante:* R$ 800 por pessoa (-20%")
assert e["alertado"]["pagante"] == 800
assert mp.avaliar(cmp_(790), ficha, e) == []                                   # ja avisado: -1% a mais nao repete
assert mp.avaliar(cmp_(750), ficha, e)[0].startswith("📉")                       # caiu >5% abaixo do ultimo aviso
assert mp.avaliar(dict(pag(800), comparavel=False), ficha, est()) == []        # nao comparavel: sem alerta de queda
assert mp.avaliar(cmp_(920), ficha, est()) == []                                # -8%: nao e brusca
assert mp.avaliar(cmp_(1500), ficha, est()) == [] and mp.avaliar(pag(1300), ficha, est()) == []   # alta: so no resumo
e = est(); mp.avaliar(cmp_(800), ficha, e); mp.avaliar(cmp_(1000), ficha, e)   # voltou ao cotado: zera
assert "pagante" not in e["alertado"] and mp.avaliar(cmp_(800), ficha, e)
e = est(); mp.avaliar(cmp_(800), ficha, e); mp.avaliar({"pagante": None, "comparavel": True}, ficha, e)
assert e["alertado"]["pagante"] == 800 and mp.avaliar(cmp_(800), ficha, e) == []   # Google falhou: nao reseta
assert mp.avaliar({"aviso": "card na coluna errada"}, ficha, est()) == []        # aviso da IA: so no resumo
# milhas: queda brusca contra a checagem mais antiga guardada
mi = lambda n: {"milhas": {"programa": "smiles", "milhas": n}}
h = {"historico": [dict(mi(28000), quando="2026-12-11T09:30-03:00")], "alertado": {}}
assert mp.avaliar(mi(20000), ficha, h)[0].startswith("📉 *Queda brusca em milhas:* 28.000 → 20.000 por pessoa (smiles, -29% desde 11/12 09:30)")
assert mp.avaliar(mi(27000), ficha, {"historico": h["historico"], "alertado": {}}) == []

# Google Voos: rotulo real (11/12/2026) -> voo; filtro de paradas/conexao
import google_voos as gvs
v = gvs.ler_rotulo("Preço total a partir de 3083 Reais brasileiros, ida e volta. Voo da LATAM com 1 parada. Operado por "
    "Latam Airlines Brasil. Sai do aeroporto Aeroporto Internacional de Maceió às 02:10 do dia segunda-feira, março 15 e "
    "chega no aeroporto Arturo Merino Benitez International Airport às 14:55 do dia segunda-feira, março 15. Duração "
    "total: 12h 45 min.  Parada (1 de 1) de 5h 25 min no aeroporto Aeroporto Internacional de São Paulo/Guarulhos, "
    "emSão Paulo. Selecionar voo")
assert (v["valor"], v["cia"], v["paradas"], v["saida"], v["duracao_min"], v["maior_conexao_min"], v["ida_e_volta"]) == \
    (3083.0, "LATAM", 1, "02:10", 765, 325, True), v
d = gvs.ler_rotulo("A partir de 2011 Reais brasileiros. Voo direto da LATAM. Sai do aeroporto X às 18:10 do dia y e "
    "chega no aeroporto Z às 21:00 do dia y. Duração total: 2h 50 min.   Selecionar voo")
assert (d["valor"], d["cia"], d["paradas"], d["duracao_min"]) == (2011.0, "LATAM", 0, 170)
assert v["conexoes"] == ["São Paulo"], v["conexoes"]
assert v["origem"] == "Aeroporto Internacional de Maceió" and mp._aeroporto(v["origem"]) == "Maceió"
assert gvs.ler_rotulo("Estimativa das emissões de carbono: 180 quilos.") is None
lim = {"max_paradas": 1, "max_conexao_horas": 4, "max_duracao_horas": 14}
assert not mp._cabe(v, lim) and mp._cabe(v, dict(lim, max_conexao_horas=6))   # conexao de 5h25 so passa com 6h

# seats.aero: mais barato por programa respeitando paradas, duracao e assentos; taxa em centavos
import seats_aero
t = lambda prog, mi, **k: dict({"Source": prog, "Cabin": "economy", "MileageCost": mi, "Stops": 0, "TotalDuration": 180,
                                "RemainingSeats": 9, "TotalTaxes": 4800, "TaxesCurrency": "BRL",
                                "FlightNumbers": "G31234", "DepartsAt": "2027-01-24T10:00:00Z"}, **k)
disp = [{"AvailabilityTrips": [t("smiles", 30000), t("smiles", 20000, Stops=2), t("smiles", 25000, RemainingSeats=1),
                               t("latam", 19000, TotalDuration=900), t("latam", 22000)]}]
m = seats_aero.melhores(disp, pax=2, max_paradas=1, max_duracao_min=600)
assert (m["smiles"]["milhas"], m["smiles"]["taxas"], m["latam"]["milhas"]) == (30000, 48.0, 22000), m
assert m["smiles"].get("origem") is None
assert seats_aero.melhores([{"AvailabilityTrips": [t("azul", 9000, OriginAirport="VCP")]}])["azul"]["origem"] == "VCP"

# orcamento: caso real 11/12 - 2 pessoas, ate 5 mil (2500/pessoa), pagante 2134 -> atencao maxima, avisa so 1x
ach = {"pagante": {"valor": 2134.0, "volta": "2027-02-10", "origem": "Aeroporto Internacional de Brasília", "voo": "LATAM saída 06:00, direto"},
       "orcamento": 2500.0, "passageiros": 2, "busca": "BSB/CNF→LIS", "leitura": "quer ir em fevereiro, alvo 5 mil"}
e = est()
fr = mp.avaliar(ach, ficha, e)
assert fr == ["🔥 *Entrou no orçamento do cliente*"], fr
assert mp.avaliar(ach, ficha, e) == []                                           # ja dentro: nao repete
assert mp.avaliar({"pagante": None, "orcamento": 2500.0}, ficha, e) == []         # Google falhou: segue "dentro"
assert mp.avaliar(ach, ficha, e) == []
assert mp.avaliar(dict(ach, pagante={"valor": 2800.0}), ficha, e) == [] and mp.avaliar(ach, ficha, e) == fr  # saiu e voltou
assert mp.avaliar(ach, ficha, {"historico": [{"no_orcamento": True}]}) == []     # estado de antes da regra
assert not mp.no_orcamento(dict(ach, orcamento=None)) and not mp.no_orcamento(dict(ach, orcamento=2000.0))
txt = mp.mensagem([{"ficha": {"cliente": "Cliente X", "titulo": "Lisboa", "responsavel": None, "passageiros": 2},
                    "achado": ach, "frases": fr}], ["Ana", "Bia"])
assert txt.startswith("🚨 *ALERTA DE PREÇO*") and "🙋 *Quem verifica:* @Ana @Bia" in txt and "ATENÇÃO MÁXIMA" in txt
assert "R$ 2.134 × 2 = *R$ 4.268* (cliente pediu até R$ 5.000)" in txt, txt
assert "saindo de *Brasília*" in txt and "(total R$ 4.268 para 2)" in txt and "Entrou no orçamento" not in txt
txt = mp.mensagem([{"ficha": {"cliente": "Ana", "responsavel": "Ana"}, "achado": {"busca": "x"}, "frases": []}], ["Ana", "Bia"])
assert "@Ana" in txt and "@Bia" not in txt
# dono: CRM se for atendente; senao quem do time mais falou nesta demanda; senao ninguem (marca o time todo)
mp.ga.ATENDENTES[:] = ["Ana", "Bia"]
fala = ["CLIENTE", "EQUIPE(Lucas)", "EQUIPE(Ana)", "EQUIPE(Ana)", "EQUIPE(celular)", "LUNA"]
assert mp._dono("Bia Souza", fala) == "Bia"
assert mp._dono("Lucas Dono", fala) == "Ana" and mp._dono(None, fala) == "Ana"
assert mp._dono("Lucas Dono", ["EQUIPE(Lucas)", "EQUIPE(celular)", "CLIENTE"]) is None

# resumos: abertura (vs cotado, vs ontem, avisos) e fechamento (abriu/menor/maior/agora); oportunidade primeiro
import datetime as dt
hoje = "2026-12-12"
agora = dt.datetime(2026, 12, 12, 9, 30, tzinfo=mp.ga.BRT)
e1 = {"dias": {"2026-12-11": {"ultimo": 2300.0, "primeiro": 2400.0, "min": 2300.0, "max": 2400.0}}}
for hora, v in (("09:30", 2300.0), ("14:00", 2134.0), ("21:30", 2200.0)):
    mp._atualizar_dia(e1, hoje, hora, v)
mp._atualizar_dia(e1, hoje, "22:00", None)                                        # Google falhou: nao apaga o dia
assert e1["dias"][hoje] == {"primeiro": 2300.0, "ultimo": 2200.0, "min": 2134.0, "min_hora": "14:00", "max": 2300.0}
assert mp._ontem(e1, hoje) == 2300.0 and mp._ontem({}, hoje) is None
for d in ("01", "02", "03", "04", "05"):
    mp._atualizar_dia(e1, "2026-12-" + d, "10:00", 1.0)
assert len(e1["dias"]) == mp.DIAS_GUARDADOS
c1 = {"ficha": {"cliente": "Cliente X", "titulo": "Lisboa", "responsavel": "Ana", "passageiros": 2, "valor_enviado_por_pax": 2530.0},
      "achado": dict(ach, comparavel=True, aviso=None, monitorar=True), "e": e1}
c2 = {"ficha": {"cliente": "Cliente Y", "responsavel": None},
      "achado": {"busca": "NAT→GRU", "pagante": None, "monitorar": True, "google_ok": True, "aviso": "datas da conversa não batem com a cotação"},
      "e": {}}
e1["dias"] = {"2026-12-11": {"ultimo": 2300.0}, hoje: {"primeiro": 2300.0, "ultimo": 2134.0, "min": 2134.0, "min_hora": "14:00", "max": 2300.0}}
ab = mp.resumo([c2, c1], "abertura", agora, ["Ana", "Bia"])
assert ab.startswith("☀️ *MONITORAMENTO · ABERTURA DO DIA* · 12/12\n2 clientes monitorados · 🔥 1 dentro do orçamento")
assert ab.index("Cliente X") < ab.index("Cliente Y")
assert "📊 *Vs cotado:* R$ 2.530 → R$ 2.134 (-16%)" in ab and "📅 *Vs ontem:* R$ 2.300 → R$ 2.134 (-7%)" in ab
assert "⚠️ *Atenção:* datas da conversa" in ab and "nenhum voo dentro do que o cliente aceita" in ab
assert "@Ana" in ab and "@Ana @Bia" in ab
c3 = dict(c2, achado=dict(c2["achado"], google_ok=False, aviso=None))
assert "o Google não respondeu nesta checagem" in mp.resumo([c3], "abertura", agora)
class GV:                                                                          # buscar_pagante: nao ha voo x Google mudo
    def __init__(s, voos): s.voos = voos
    def buscar(s, *a): return s.voos
pedido = {"datas_google": [{"ida": "2099-01-10", "volta": ""}], "origens": ["A"], "destinos": ["B"],
          "max_paradas": 0, "max_conexao_horas": 1, "max_duracao_horas": 5}
longo = {"valor": 900.0, "cia": "X", "paradas": 1, "origem": None, "saida": "10:00", "chegada": None, "duracao_min": 300,
         "maior_conexao_min": 200, "conexoes": ["Y"], "ida_e_volta": False}
assert mp.buscar_pagante(GV([]), pedido) == (None, False) and mp.buscar_pagante(GV([longo]), pedido) == (None, True)
r, ok = mp.buscar_pagante(GV([dict(longo, paradas=0, maior_conexao_min=0, conexoes=[])]), pedido)
assert ok and r["valor"] == 900.0 and r["voo"] == "X saída 10:00, direto"
fe = mp.resumo([c1, c2], "fechamento", agora, ["Ana", "Bia"])
assert fe.startswith("🌙 *MONITORAMENTO · FECHAMENTO DO DIA*")
assert "📅 *Hoje:* abriu R$ 2.300 · menor R$ 2.134 (14:00) · maior R$ 2.300 · agora R$ 2.134" in fe
assert "⚠️ *Segue pendente:* datas da conversa" in fe and "Vs ontem" not in fe
# 4 resumos por dia (09h30, 14h, 18h, 22h): cada um 1x, na 1a rodada a partir do horario, dentro da tolerancia
at = lambda h, m=0: dt.datetime(2026, 12, 12, h, m, tzinfo=mp.ga.BRT)
feitos = lambda *ks: {k: hoje for k in ks}
assert mp.resumo_devido({}, at(9, 29)) is None and mp.resumo_devido({}, at(9, 30)) == "abertura"
assert mp.resumo_devido(feitos("abertura"), at(10)) is None and mp.resumo_devido({}, at(12, 59)) == "abertura" and mp.resumo_devido({}, at(13)) is None
assert mp.resumo_devido(feitos("abertura"), at(13, 59)) is None and mp.resumo_devido(feitos("abertura"), at(14)) == "tarde"
assert mp.resumo_devido(feitos("abertura", "tarde"), at(14, 30)) is None
assert mp.resumo_devido(feitos("abertura", "tarde"), at(18)) == "fim_tarde"
assert mp.resumo_devido(feitos("abertura", "tarde", "fim_tarde"), at(21, 30)) is None
assert mp.resumo_devido(feitos("abertura", "tarde", "fim_tarde"), at(22)) == "fechamento"
assert mp.resumo_devido(feitos("abertura", "tarde", "fim_tarde", "fechamento"), at(22)) is None
assert mp.resumo_devido({"abertura": "2026-12-11"}, at(9, 30)) == "abertura"        # outro dia
assert mp.resumo_devido(feitos("abertura"), at(16)) is None                         # tarde perdida (>2h): pula
for tipo, cab in (("tarde", "🌤️ *MONITORAMENTO · INÍCIO DA TARDE*"), ("fim_tarde", "🌇 *MONITORAMENTO · FINAL DA TARDE*")):
    x = mp.resumo([c1, c2], tipo, agora, ["Ana", "Bia"])
    assert x.startswith(cab) and "📅 *Hoje:* abriu" in x and "Vs ontem" not in x
print(ab)
print("ok")
