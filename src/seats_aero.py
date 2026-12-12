"""Milhas pelo seats.aero (conector publico, sem conta) convertidas em R$ pela mesma conta da extensao.

Busca: POST https://seats.aero/mcp (get_flights, JSON-RPC). Sem conta so enxerga partidas ate hoje+60; a API Pro
nao e liberada para o Brasil. Programas: os que o felip-ai cota (ver CIA_DO_PROGRAMA). Valores por pessoa, por trecho.
Conversao: rota /api/extensao/precificar do painel (milheiro do felip-ai por faixa de 10k, com as mesmas regras
de override e margem da extensao).
"""

import json
import os
import re
import urllib.request

URL = "https://seats.aero/mcp"
# programa no seats.aero -> `cia` da rota da extensao (so os que o felip-ai cota: sem milheiro nao vira R$)
CIA_DO_PROGRAMA = {"smiles": "smiles", "latam": "latam", "azul": "azul", "american": "aa", "iberia": "iberia",
                   "copa": "copa"}
PROGRAMAS = tuple(CIA_DO_PROGRAMA)
DIAS_ALCANCE = 60
PAINEL = os.environ.get("PAINEL_WEB_URL", "https://lf-viagens-admin.vercel.app").rstrip("/")


def _post(url, corpo, headers):
    req = urllib.request.Request(url, data=json.dumps(corpo).encode(), headers=dict(
        {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
         "User-Agent": "monitor-precos/1.0"}, **headers))
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())


def buscar(origens, destinos, de, ate, max_paradas):
    """Voos crus da janela [de, ate], so economica: os 50 mais baratos em milhas de cada programa."""
    voos = []
    for programa in PROGRAMAS:
        r = _post(URL, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "get_flights", "arguments": {
                "origins": origens, "destinations": destinos, "start_date": de, "end_date": ate,
                "programs": [programa], "cabin": "economy", "max_stops": max_paradas, "max_results": 50}}}, {})
        res = r.get("result")
        if not res or res.get("isError"):
            raise RuntimeError("seats.aero recusou a busca")
        voos += (res.get("structuredContent") or {}).get("flights") or []
    return voos


def _taxa(texto):
    """'R$147.49 BRL' -> (147.49, 'BRL')."""
    m = re.search(r"([\d,]+(?:\.\d+)?)\s*([A-Z]{3})\s*$", texto or "")
    return (float(m.group(1).replace(",", "")), m.group(2)) if m else (0.0, "BRL")


def melhores(voos, pax=1, max_paradas=1, max_duracao_min=None):
    """-> {programa: trecho com menos milhas} dentro das restricoes do cliente."""
    saida = {}
    for v in voos:
        prog, milhas = v.get("mileage_program"), v.get("miles_price")
        if not prog or not milhas or (v.get("stops") or 0) > max_paradas:
            continue
        if max_duracao_min and (v.get("duration_minutes") or 0) > max_duracao_min:
            continue
        if v.get("remaining_seats") and v["remaining_seats"] < pax:  # 0 = a cia nao informa
            continue
        if prog in saida and milhas >= saida[prog]["milhas"]:
            continue
        taxa, moeda = _taxa(v.get("taxes"))
        saida[prog] = {"programa": prog, "milhas": int(milhas), "taxa": taxa, "moeda": moeda,
                       "origem": v.get("origin"), "destino": v.get("destination"),
                       "data": (v.get("departs_at") or "")[:10], "hora": (v.get("departs_at") or "")[11:],
                       "voo": v.get("flights"), "paradas": v.get("stops") or 0,
                       "idade_h": (v.get("minutes_old") or 0) // 60}
    return saida


def converter(trechos, chave_painel):
    """Poe em cada trecho `reais` (custo por pessoa), `cliente` (com margem) e `milheiro`, pela rota da extensao.
    Programa sem milheiro no bot fica sem `reais`."""
    for programa in {t["programa"] for t in trechos} & set(CIA_DO_PROGRAMA):
        do_programa = {str(i): t for i, t in enumerate(trechos) if t["programa"] == programa}
        r = _post(PAINEL + "/api/extensao/precificar", {
            "cia": CIA_DO_PROGRAMA[programa], "modo": "carrinho", "payload": {"voos": [
                {"chave": k, "origem": t["origem"], "destino": t["destino"], "horaPartida": t["hora"],
                 "milhas": t["milhas"], "taxa": t["taxa"], "moeda": t["moeda"], "escalas": t["paradas"]}
                for k, t in do_programa.items()]}}, {"Authorization": "Bearer " + chave_painel})
        for v in r.get("voos") or []:
            if v.get("custoRS") is not None and v.get("chave") in do_programa:
                do_programa[v["chave"]].update(reais=v["custoRS"], cliente=v.get("precoComMarkup"),
                                               milheiro=v.get("milheiroUsado"))


def melhor_opcao(ida, volta=None):
    """Programa mais barato, com ida e volta no MESMO programa: menor valor em R$; sem R$, menos milhas."""
    opcoes = []
    for prog, t in ida.items():
        if volta is not None and prog not in volta:
            continue
        pernas = [t] if volta is None else [t, volta[prog]]
        com_preco = all("reais" in x for x in pernas)
        opcoes.append({
            "programa": prog, "milhas": sum(x["milhas"] for x in pernas),
            "reais": round(sum(x["reais"] for x in pernas), 2) if com_preco else None,
            "cliente": round(sum(x.get("cliente") or x["reais"] for x in pernas), 2) if com_preco else None,
            "milheiros": [x.get("milheiro") for x in pernas] if com_preco else [],
            "data": t["data"], "volta": pernas[1]["data"] if volta is not None else None,
            "origem": t["origem"], "voo": " / ".join(x["voo"] for x in pernas if x.get("voo")),
            "idade_h": max(x["idade_h"] for x in pernas)})
    return min(opcoes, key=lambda o: (o["reais"] is None, o["reais"] or o["milhas"])) if opcoes else None
