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

# seats.aero: menos milhas por programa respeitando paradas, duracao e assentos; taxa vem como texto
import seats_aero
t = lambda prog, mi, **k: dict({"mileage_program": prog, "miles_price": mi, "stops": 0, "duration_minutes": 180,
                                "remaining_seats": 9, "taxes": "R$48.00 BRL", "flights": "G31234", "origin": "GRU",
                                "destination": "LIS", "departs_at": "2027-01-24 10:00", "minutes_old": 130}, **k)
voos = [t("smiles", 30000), t("smiles", 20000, stops=2), t("smiles", 25000, remaining_seats=1),
        t("latam", 19000, duration_minutes=900), t("latam", 22000)]
m = seats_aero.melhores(voos, pax=2, max_paradas=1, max_duracao_min=600)
assert (m["smiles"]["milhas"], m["smiles"]["taxa"], m["latam"]["milhas"]) == (30000, 48.0, 22000), m
assert (m["smiles"]["hora"], m["smiles"]["idade_h"]) == ("10:00", 2)
assert seats_aero._taxa("$1,005.60 USD") == (1005.6, "USD") and seats_aero._taxa(None) == (0.0, "BRL")

# conversao: manda pra rota da extensao e escolhe o programa pelo valor em R$, nao por menos milhas
def _rota(url, corpo, headers):
    assert url.endswith("/api/extensao/precificar") and headers["Authorization"] == "Bearer k"
    mil = {"smiles": 15.0, "latam": 25.0}[corpo["cia"]]
    return {"voos": [{"chave": v["chave"], "milheiroUsado": mil, "custoRS": v["milhas"] / 1000 * mil + v["taxa"],
                      "precoComMarkup": v["milhas"] / 1000 * mil + v["taxa"]} for v in corpo["payload"]["voos"]]}
seats_aero._post = _rota
volta = seats_aero.melhores([t("smiles", 30000), t("latam", 20000)])
seats_aero.converter(list(m.values()) + list(volta.values()), "k")
o = seats_aero.melhor_opcao(m, volta)
assert (o["programa"], o["milhas"], o["reais"], o["milheiros"]) == ("smiles", 60000, 996.0, [15.0, 15.0]), o
linha = mp._linha_milhas(o, 2)
assert "COM MILHAS: R$ 996* por pessoa (nosso custo)\n2 pessoas: R$ 1.992" in linha and "60.000 milhas Smiles" in linha, linha
sem = seats_aero.melhor_opcao(seats_aero.melhores([t("azul", 9000)]))
assert sem["reais"] is None and "sem milheiro" in mp._linha_milhas(sem, 1)
assert "60 dias" in mp._linha_milhas({"fora_do_alcance": True}, 1)
p = {"janela_ida": {"de": "2099-01-01", "ate": "2099-01-02"}, "janela_volta": {"de": "", "ate": ""}, "origens": [],
     "destinos": [], "passageiros": 1, "max_paradas": 1, "max_duracao_horas": 8}
assert mp.buscar_milhas(p, "k") == {"fora_do_alcance": True}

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
# subiu vs cotado nao e oportunidade, mesmo cabendo no orcamento; quando cai abaixo do cotado, avisa
e = est(); barato = {"valor_enviado_por_pax": 2000.0}; cotado = dict(ach, comparavel=True)
assert mp.avaliar(cotado, barato, e) == []
e["historico"] = [{"no_orcamento": True}]
assert mp.avaliar(dict(cotado, pagante={"valor": 1900.0}), barato, e) == fr
muse = lambda v: {"comparavel": True, "milhas_muse": {"status": "cotado", "custo_rs_pp": v, "milhas_pp": 10000,
                                                      "expira_em": "2099-01-01T00:00:00Z"}, "orcamento": 2500.0}
assert mp.avaliar(muse(2100.0), barato, est()) == [] and mp.avaliar(muse(1900.0), barato, est())
assert "ao vivo (Muse)" in mp.avaliar(muse(1900.0), barato, est())[0]
visto = muse(1900.0); visto["milhas_muse"]["fonte"] = "seats.aero"
assert "seats.aero (conferir na cia)" in mp.avaliar(visto, barato, est())[0] and "ao vivo" not in mp._linha_milhas_muse(visto["milhas_muse"], 2)
assert not mp.no_orcamento(dict(ach, orcamento=None)) and not mp.no_orcamento(dict(ach, orcamento=2000.0))
txt = mp.mensagem([{"ficha": {"cliente": "Cliente X", "titulo": "Lisboa", "responsavel": None, "passageiros": 2},
                    "achado": ach, "frases": fr}], ["Ana", "Bia"])
assert txt.startswith("🚨 *ALERTA DE PREÇO*") and "🙋 *Quem verifica:* @Ana @Bia" in txt and "ATENÇÃO MÁXIMA" in txt
assert "R$ 2.134 × 2 = *R$ 4.268* (cliente pediu até R$ 5.000)" in txt, txt
assert "Saindo de Brasília" in txt and "2 pessoas: R$ 4.268" in txt and "Entrou no orçamento" not in txt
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
assert ab.startswith("☀️ *MONITORAMENTO · ABERTURA DO DIA* · 12/12\n2 clientes monitorados\n🔥 *Dentro do orçamento (1):* Cliente X\n⚠️ *Com pendência (1):* Cliente Y")
assert ab.index("👤 *Cliente X*") < ab.index("👤 *Cliente Y*")
assert "📊 Desde a cotação: *caiu 16%* (era R$ 2.530)" in ab and "📅 Desde ontem: *caiu 7%* (era R$ 2.300)" in ab
assert "⚠️ *Resolver:* datas da conversa" in ab and "nenhum voo dentro do que o cliente aceita" in ab
assert "@Ana" in ab and "@Ana @Bia" in ab
c3 = dict(c2, achado=dict(c2["achado"], google_ok=False, aviso=None))
assert "a busca não respondeu nesta checagem" in mp.resumo([c3], "abertura", agora)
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
assert "📈 Hoje variou de R$ 2.134 (menor, 14:00) a R$ 2.300" in fe
assert "⚠️ *Resolver:* datas da conversa" in fe and "Desde ontem" not in fe
# 4 resumos por dia (09h30, 13h30, 17h30, 20h30; nunca na hora do gestor: 08h, 13h, 17h, 21h)
at = lambda h, m=0: dt.datetime(2026, 12, 12, h, m, tzinfo=mp.ga.BRT)
feitos = lambda *ks: {k: hoje for k in ks}
assert mp.resumo_devido({}, at(9, 29)) is None and mp.resumo_devido({}, at(9, 30)) == "abertura"
assert mp.resumo_devido(feitos("abertura"), at(10)) is None and mp.resumo_devido({}, at(12, 59)) == "abertura" and mp.resumo_devido({}, at(13)) is None
assert mp.resumo_devido(feitos("abertura"), at(13, 29)) is None and mp.resumo_devido(feitos("abertura"), at(13, 30)) == "tarde"
assert mp.resumo_devido(feitos("abertura", "tarde"), at(14)) is None
assert mp.resumo_devido(feitos("abertura", "tarde"), at(17, 30)) == "fim_tarde"
assert mp.resumo_devido(feitos("abertura", "tarde", "fim_tarde"), at(20, 29)) is None
assert mp.resumo_devido(feitos("abertura", "tarde", "fim_tarde"), at(20, 30)) == "fechamento"
assert mp.resumo_devido(feitos("abertura", "tarde", "fim_tarde", "fechamento"), at(20, 30)) is None
assert mp.resumo_devido({"abertura": "2026-12-11"}, at(9, 30)) == "abertura"        # outro dia
assert mp.resumo_devido(feitos("abertura"), at(16)) is None                      # tarde perdida (>2h): pula
for tipo, cab in (("tarde", "🌤️ *MONITORAMENTO · INÍCIO DA TARDE*"), ("fim_tarde", "🌇 *MONITORAMENTO · FINAL DA TARDE*")):
    x = mp.resumo([c1, c2], tipo, agora, ["Ana", "Bia"])
    assert x.startswith(cab) and "📈 Hoje variou" in x and "Desde ontem" not in x
txt = mp.mensagem([{"ficha": {"cliente": "Z", "coluna": "Proposta Enviada"}, "achado": {"busca": "x"}, "frases": []}])
assert "📌 *Etapa no CRM:* Proposta Enviada" in txt
# voo do comprarviagem quebrado em ida e volta; acima do orcamento diz quanto; card nunca e partido entre mensagens
junto = mp._linhas_pagante({"valor": 1.0, "voo": "Delta ida e volta (1 reserva): ida 22:55 direto · volta 22:50 direto"}, 1)
assert "Delta · ida e volta na mesma reserva\n• Ida: sai 22:55, direto\n• Volta: sai 22:50, direto" in junto, junto
# dinheiro x milhas na mesma base: sem margem compara com o custo, com margem compara com o preco ao cliente
duas = {"pagante": {"valor": 1000.0, "sem_margem": True}, "milhas": {"reais": 1200.0, "cliente": 1500.0}}
assert mp._mais_barato(duas) == "⚖️ *Mais barato hoje: em dinheiro* (R$ 200 a menos por pessoa)"
assert "R$ 500 a menos" in mp._mais_barato(dict(duas, pagante={"valor": 1000.0})) and mp._mais_barato({}) is None
acima = mp.mensagem([{"ficha": {"cliente": "W"}, "achado": dict(ach, orcamento=2000.0), "frases": []}])
assert "hoje está R$ 134 acima" in acima and "ATENÇÃO" not in acima
assert mp._trecho(dict(pedido, passageiros=2)) == "🛫 *A → B* · 2 pessoas\n📅 10/01 (só ida)"
grande = "cabeçalho" + "".join("\n\n━━\n👤 %d\n\n%s\n\nfim%d" % (i, "x" * 900, i) for i in range(6))
pedacos = mp.ga.partes(grande)
assert len(pedacos) == 2 and "\n\n".join(pedacos) == grande
assert all(p.count("👤") == p.count("\n\nfim") for p in pedacos)
print(ab)
print("ok")
