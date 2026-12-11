"""Milhas pela API do seats.aero (plano Pro da conta da agencia): busca todas as datas de uma janela numa chamada.

Cached Search: GET https://seats.aero/partnerapi/search, header Partner-Authorization (chave em seats.aero/settings).
Programas: Smiles, LATAM Pass e Azul. Cada disponibilidade traz `AvailabilityTrips` (com include_trips) e e
de la que sai voo, paradas, duracao, taxas e assentos - o resumo por cabine nao tem taxa.
"""

import json
import os
import urllib.parse
import urllib.request

URL = "https://seats.aero/partnerapi/search"
PROGRAMAS = "smiles,latam,azul"
# shortcut: cambio fixo para taxa cobrada em moeda estrangeira (ex.: USD); trocar por cotacao do dia se pesar.
CAMBIO = {"BRL": 1.0, "USD": 5.5, "EUR": 6.0}


def chave():
    return os.environ.get("SEATS_AERO_API_KEY", "")


def buscar(origens, destinos, de, ate, chave_api):
    """Disponibilidades cruas (com trips) da janela [de, ate], so economica."""
    q = urllib.parse.urlencode({
        "origin_airport": ",".join(origens), "destination_airport": ",".join(destinos),
        "start_date": de, "end_date": ate, "sources": PROGRAMAS, "cabins": "economy",
        "include_trips": "true", "take": 1000})
    req = urllib.request.Request("%s?%s" % (URL, q), headers={
        "Partner-Authorization": chave_api, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode()).get("data") or []


def melhores(disponibilidades, pax=1, max_paradas=1, max_duracao_min=None):
    """-> {programa: trecho mais barato em milhas} dentro das restricoes do cliente.
    Trecho: {programa, milhas, taxas (R$), data, voo, paradas, duracao_min}."""
    saida = {}
    for d in disponibilidades:
        for t in d.get("AvailabilityTrips") or []:
            if (t.get("Cabin") or "economy").lower() != "economy" or not t.get("MileageCost"):
                continue
            if (t.get("Stops") or 0) > max_paradas:
                continue
            if max_duracao_min and (t.get("TotalDuration") or 0) > max_duracao_min:
                continue
            if t.get("RemainingSeats") and t["RemainingSeats"] < pax:  # 0 = a cia nao informa
                continue
            prog = t.get("Source") or d.get("Source")
            # TotalTaxes vem em centavos da moeda TaxesCurrency
            taxas = (t.get("TotalTaxes") or 0) / 100 * CAMBIO.get(t.get("TaxesCurrency") or "BRL", 5.5)
            atual = saida.get(prog)
            if atual is None or (t["MileageCost"], taxas) < (atual["milhas"], atual["taxas"]):
                saida[prog] = {"programa": prog, "milhas": int(t["MileageCost"]), "taxas": round(taxas, 2),
                               "data": (t.get("DepartsAt") or d.get("Date") or "")[:10],
                               "origem": t.get("OriginAirport") or (d.get("Route") or {}).get("OriginAirport"),
                               "voo": t.get("FlightNumbers"), "paradas": t.get("Stops") or 0,
                               "duracao_min": t.get("TotalDuration")}
    return saida
