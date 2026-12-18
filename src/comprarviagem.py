"""Tarifa pagante pelo nosso site comprarviagem.com.br/lfviagens (white-label da LF na Oner Travel). API JSON anonima,
sem navegador: responde ate de IP de datacenter (VPS, Actions), onde o Google bloqueia.
Preco (18/12/2026, comparado com Google Voos/cia):
- NACIONAL: o que o site mostra (price.total), quase sempre a menos de 3% do Google (6 rotas).
- INTERNACIONAL: sem a margem do site (passengerPrices.totalByType): TAP FOR-LIS ida e volta 4.159,33 x Google 4.160;
  LATAM REC-SCL e NAT-LIM e Iberia REC-AMS na mesma linha. O preco do site fica 7-14% acima. Low-cost que o site nao
  vende (JetSMART) nao aparece: o monitor soma o Google quando ele responde.

Validado em 18/12/2026 (6 rotas):
- Busca ida e volta trava a volta na cia da ida (escolheu LATAM na ida, a volta so lista LATAM).
- LATAM e Gol dao desconto na ida e volta da mesma cia (REC-GRU LATAM: ida 1.050 na ida e volta x 1.150 so ida).
- Por isso cada data compara as duas coisas: ida e volta na mesma cia (1 reserva) x cada trecho buscado so ida
  (2 reservas, pode misturar LATAM na ida e Gol na volta). Fica o menor.

Uso: com ComprarViagem() as cv: cv.antecipar([(o, d, ida, volta), ...]); cv.melhor([(o, d), ...], ida, volta, cabe)
"""

import concurrent.futures as cf
import datetime as dt
import json
import random
import threading
import time
import urllib.request

from crm_regras import eh_brasileiro

API = "https://serverless.api.onertravel.com/api/flight/v1/search"
CABECALHOS = {  # os mesmos que o site manda; token vazio = visitante anonimo
    "Content-Type": "application/json", "Accept": "application/json, text/plain, */*", "Authorization": "Bearer ",
    "Language": "4", "Currencie": "1", "Currency": "1", "Platform": "WEBAPP", "InstitutionId": "23",
    "AgentId": "86911", "ApplicationAccessType": "1", "ApplicationName": "COMPRARVIAGEM", "isPackage": "false",
    "Origin": "https://www.comprarviagem.com.br", "Referer": "https://www.comprarviagem.com.br/",
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/143.0.0.0 Safari/537.36"}
FILTRO = {"maxStopsEnum": 0, "startPrice": None, "endPrice": None}
CIAS = {"LA": "LATAM", "G3": "Gol", "AD": "Azul"}
INTERVALO, ESTAVEL, MAX_SEGUNDOS = 4, 3, 90  # as fontes (cada cia) chegam aos poucos: para quando o total se repete
# Ritmo de gente, nao de robo (pedido do Lucas, 18/12): e o nosso proprio site e nao pode chamar atencao.
# No maximo 2 buscas abertas ao mesmo tempo, cada uma comecando 8-14 s depois da anterior (~0,5 chamada/s no total).
SIMULTANEAS, ESPACO_MIN, ESPACO_MAX = 2, 8, 14
ESPACO_VOLTA = (3, 6)  # pedir a volta = clicar num voo da busca ja aberta, como a pessoa faz
MAX_CIAS_VOLTA = 3  # ida e volta: so abre a volta das 3 cias com ida mais barata (internacional lista 10+ cias)
ORCAMENTO_RODADA = 18 * 60  # passou disso na rodada, nao abre busca nova (o card cai no Google): o job tem 30 min


def _post(url, corpo):
    req = urllib.request.Request(url, json.dumps(corpo).encode(), CABECALHOS)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def _aguardar(pagina, estavel=ESTAVEL):
    """Repete `pagina()` ate o total de voos se repetir ESTAVEL vezes. O total oscila (ja voltou 0 no meio da busca),
    entao zero nao conta como estavel; rota sem voo nenhum devolve [] ao fim de MAX_SEGUNDOS."""
    ultimo, iguais, r, fim = None, 0, {}, time.monotonic() + MAX_SEGUNDOS
    while time.monotonic() < fim:
        time.sleep(INTERVALO)
        r = pagina()
        n = r.get("totalFlightsCount") or 0
        iguais = iguais + 1 if n and n == ultimo else 0
        ultimo = n
        if iguais >= estavel - 1:
            break
    return r.get("flights") or []


def _quando(p):
    d, h = p["date"], p["time"]
    return dt.datetime(d["year"], d["month"], d["day"], h["hour"], h["minute"])


def voo(v, sem_margem=False):
    """Voo da API -> mesmo formato do google_voos (o monitor filtra os dois com a mesma regra) + chave e tarifa.
    sem_margem (internacional): valor sem a margem do site, que e o que bate com a cia."""
    j, segs = v["journey"], v["journey"].get("segments") or []
    conexoes = [(_quando(b["departure"]) - _quando(a["destination"])) for a, b in zip(segs, segs[1:])]
    cia = j["marketingAirline"]["iata"]
    pp = (v["price"].get("passengerPrices") or [{}])[0]
    valor = pp.get("totalByType") if sem_margem else None
    return {"valor": float(valor or v["price"]["total"]), "cia": CIAS.get(cia, j["marketingAirline"]["name"].strip().title()),
            "paradas": j["numberOfStops"], "saida": "%02d:%02d" % (j["departure"]["time"]["hour"],
                                                                  j["departure"]["time"]["minute"]),
            "duracao_min": int((_quando(j["destination"]) - _quando(j["departure"])).total_seconds() // 60),
            "maior_conexao_min": int(max(conexoes, default=dt.timedelta()).total_seconds() // 60),
            "conexoes": [s["destination"]["iata"] for s in segs[:-1]], "origem": j["departure"]["iata"],
            "tarifa": (j.get("fareClass") or {}).get("airlineFareFamily"), "chave": v["key"]}


def descrever(v):
    conex = "direto" if not v["paradas"] else "%d parada%s %s" % (
        v["paradas"], "s" if v["paradas"] > 1 else "", "/".join(v["conexoes"]))
    return "%s %s %s%s" % (v["cia"], v["saida"], conex, " (%s)" % v["tarifa"].title() if v.get("tarifa") else "")


class ComprarViagem:
    def __init__(self):
        self._pool = cf.ThreadPoolExecutor(SIMULTANEAS)
        self._inicio = self._ultima = time.monotonic() - ESPACO_MAX
        self._fila = threading.Lock()
        self._cache, self._trava = {}, threading.Lock()
        self.buscas = self.falhas = self.vazias = 0  # contadores da rodada (o log do repo publico so mostra numeros)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._pool.shutdown(wait=False, cancel_futures=True)

    def _futuro(self, chave, fn, *args):
        with self._trava:  # a mesma busca pedida por 2 cards/datas sai 1 vez so
            if chave not in self._cache:
                self._cache[chave] = self._pool.submit(fn, *args)
            return self._cache[chave]

    def _buscar(self, o, d, ida, volta):
        self.buscas += 1
        try:
            return self._buscar_uma(o, d, ida, volta)
        except Exception:
            self.falhas += 1
            raise

    def _vez(self, espaco=(ESPACO_MIN, ESPACO_MAX)):
        """Espera a vez de abrir uma busca: espaco aleatorio desde a anterior e teto de tempo da rodada."""
        with self._fila:
            espera = self._ultima + random.uniform(*espaco) - time.monotonic()
            if espera > 0:
                time.sleep(espera)
            if time.monotonic() - self._inicio > ORCAMENTO_RODADA:
                raise TimeoutError("tempo da rodada esgotado")
            self._ultima = time.monotonic()

    def _buscar_uma(self, o, d, ida, volta):
        self._vez()
        k = _post(API, {"departureDate": ida + "T00:00:00.000Z", "returnDate": volta + "T00:00:00.000Z" if volta else None,
                        "departureStation": o, "arrivalStation": d, "paxAdtCount": 1, "paxChdCount": 0,
                        "paxInfCount": 0})["searchKey"]
        corpo = {"searchKey": k, "page": 1, "pageSize": 200, "filter": FILTRO, "ordinationEnum": 0}
        sm = not (eh_brasileiro(o) and eh_brasileiro(d))
        voos = [voo(v, sm) for v in _aguardar(lambda: _post(API + "/outbound", corpo))]
        self.vazias += not voos
        return k, voos

    def _volta(self, k, chave_ida, sem_margem=False):
        self._vez(ESPACO_VOLTA)
        corpo = {"searchKey": k, "flightKey": chave_ida, "page": 1, "pageSize": 200, "filter": FILTRO, "ordinationEnum": 0}
        return [voo(v, sem_margem) for v in _aguardar(lambda: _post(API + "/inbound", corpo), estavel=2)]  # a busca ja terminou na ida

    def _busca(self, o, d, ida, volta=None):
        return self._futuro(("busca", o, d, ida, volta), self._buscar, o, d, ida, volta)

    def antecipar(self, combos):
        """Enfileira ja as buscas de um card [(origem, destino, ida, volta)]; melhor() so espera o resultado."""
        for o, d, ida, volta in combos:
            self._busca(o, d, ida)
            if volta:
                self._busca(d, o, volta)
                self._busca(o, d, ida, volta)

    def melhor(self, pares, ida, volta, cabe):
        """-> (opcao mais barata que `cabe` aceita ou None, o site respondeu?). Opcao: {valor, ida, volta (voo ou
        None), junto (True = ida e volta na mesma reserva/cia)}. Valor por pessoa, ida + volta."""
        respondeu = False

        def menor(futuros):
            nonlocal respondeu
            achados = []
            for f in futuros:
                try:
                    voos = f.result()[1]
                    achados += voos
                    respondeu = respondeu or bool(voos)  # vazia = o site nao respondeu a tempo: o Google confere
                except Exception as erro:
                    print("comprarviagem: busca falhou (%s)" % type(erro).__name__)
            return min((v for v in achados if cabe(v)), key=lambda v: v["valor"], default=None)

        i = menor([self._busca(o, d, ida) for o, d in pares])
        if not volta:
            return ({"valor": i["valor"], "ida": i, "volta": None, "junto": False} if i else None), respondeu
        v = menor([self._busca(d, o, volta) for o, d in pares])
        opcoes = [{"valor": round(i["valor"] + v["valor"], 2), "ida": i, "volta": v, "junto": False}] if i and v else []
        # ida e volta na mesma busca: por cia, a ida mais barata que cabe e a volta mais barata que o site libera pra ela
        voltas = []
        for o, d in pares:
            try:
                k, idas = self._busca(o, d, ida, volta).result()
            except Exception as erro:
                print("comprarviagem: ida e volta falhou (%s)" % type(erro).__name__)
                continue
            respondeu = respondeu or bool(idas)
            sm = not (eh_brasileiro(o) and eh_brasileiro(d))
            por_cia = {}
            for x in idas:  # ida mais barata que cabe, por cia
                if cabe(x) and (x["cia"] not in por_cia or x["valor"] < por_cia[x["cia"]]["valor"]):
                    por_cia[x["cia"]] = x
            for ic in sorted(por_cia.values(), key=lambda x: x["valor"])[:MAX_CIAS_VOLTA]:
                voltas.append((ic, self._futuro(("volta", k, ic["chave"]), self._volta, k, ic["chave"], sm)))
        for ic, f in voltas:
            try:
                vc = min((x for x in f.result() if cabe(x)), key=lambda x: x["valor"], default=None)
            except Exception as erro:
                print("comprarviagem: volta falhou (%s)" % type(erro).__name__)
                continue
            if vc:
                opcoes.append({"valor": round(ic["valor"] + vc["valor"], 2), "ida": ic, "volta": vc, "junto": True})
        return min(opcoes, key=lambda x: (x["valor"], not x["junto"]), default=None), respondeu  # empate: 1 reserva so
