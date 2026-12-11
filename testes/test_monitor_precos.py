"""Teste rapido da regra de alerta do monitor de precos (dados sinteticos). Uso: python3 testes/test_monitor_precos.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import monitor_precos as mp

ficha = {"valor_enviado_por_pax": 1000.0}
pag = lambda v: {"pagante": {"valor": v}}

# 1a checagem: compara com o enviado so se a busca e comparavel
assert mp.avaliar(dict(pag(800), comparavel=True), ficha, None)[0].startswith("📉 *Pagante caiu:*")
assert mp.avaliar(dict(pag(800), comparavel=False), ficha, None) == []
assert mp.avaliar(dict(pag(980), comparavel=True), ficha, None) == []          # -2% e -R$ 20: ruido
# depois: compara com a checagem anterior
assert mp.avaliar(pag(1300), ficha, pag(1100))[0].startswith("📈 *Pagante subiu:*")  # +18%
assert mp.avaliar(pag(1080), ficha, pag(1100)) == []                            # +/-2%: nada
f = mp.avaliar(dict(pag(950), comparavel=True), ficha, pag(1050))                # -9,5% e cruzou o enviado
assert len(f) == 2 and f[1].startswith("🎯")
# milhas: so contra a checagem anterior
mi = lambda n: {"milhas": {"programa": "smiles", "milhas": n}}
assert mp.avaliar(mi(20000), ficha, mi(28000))[0].startswith("📉 *Milhas caíram:* 28.000 → 20.000")
assert mp.avaliar(mi(20000), ficha, None) == []
# aviso da IA vira alerta uma vez; igual na rodada seguinte nao repete
assert mp.avaliar({"aviso": "card na coluna errada"}, ficha, None) == ["⚠️ *Atenção:* card na coluna errada"]
assert mp.avaliar({"aviso": "card na coluna errada"}, ficha, {"aviso": "card na coluna errada"}) == []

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
fr = mp.avaliar(ach, ficha, {"pagante": {"valor": 2134.0}})
assert fr == ["🔥 *Entrou no orçamento do cliente*"], fr
assert mp.avaliar(ach, ficha, {"pagante": {"valor": 2134.0}, "no_orcamento": True}) == []
assert not mp.no_orcamento(dict(ach, orcamento=None)) and not mp.no_orcamento(dict(ach, orcamento=2000.0))
txt = mp.mensagem([{"ficha": {"cliente": "Cliente X", "titulo": "Lisboa", "responsavel": None, "passageiros": 2},
                    "achado": ach, "frases": fr}], ["Ana", "Bia"])
assert "🙋 *Quem verifica:* @Ana @Bia" in txt and "ATENÇÃO MÁXIMA" in txt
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
print(mp.mensagem([{"ficha": {"cliente": "Cliente X", "titulo": "Lisboa", "responsavel": None, "passageiros": 2},
                    "achado": ach, "frases": fr + ["📉 *Pagante caiu:* R$ 2.134 por pessoa (-16% vs o que enviamos, R$ 2.530)"]}], ["Ana", "Bia"]))
print("ok")
