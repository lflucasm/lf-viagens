"""Grava as cotacoes ao vivo de milhas do Muse no repo PUBLICO (ponte Muse -> monitor).

Entrada: JSON schema v1 via arquivo. Saida: dados/cotacoes-milhas-muse.json
(o workflow commita). O monitor_precos.py le esse arquivo, casa card_hash ->
card internamente (sha1(card)[:8]) e alerta o time no grupo.

Repo publico = sanitizacao estrita: so campos da allowlist abaixo entram no
arquivo. Nada de nome, telefone, conversa, id real do card/cotacao Volly,
valor cotado ou orcamento do cliente (o monitor ja tem isso no Supabase).
Campo fora da allowlist e descartado, nao gravado.

Uso:
    python3 src/gravar_cotacoes_milhas.py validar entrada.json
    python3 src/gravar_cotacoes_milhas.py gravar entrada.json
"""

import datetime as dt
import json
import os
import re
import sys

ARQUIVO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "dados",
                       "cotacoes-milhas-muse.json")
STATUS = ("cotado", "sem_opcao_nos_limites", "sem_voos", "nao_verificado")
PROGRAMAS = ("smiles", "latam", "azul", "aa", "iberia", "copa", "lifemiles", "british", "qatar", "aeroplan", "lufthansa")
DIAS_SEATS = 60  # os termos do seats.aero proibem mostrar em publico voo a mais de 60 dias, e este arquivo e publico
MAX_COTACOES = 60
# Allowlist publica (schema v1 sanitizado). observacao/preco_cliente ficam fora.
CAMPOS = ("card_hash", "status", "programa", "tarifa", "rota", "datas",
          "passageiros", "milhas_pp", "taxa_pp", "custo_rs_pp", "milheiro",
          "milheiro_fonte", "milheiro_janela", "dentro_dos_limites", "voos", "trechos",
          "cotado_em", "expira_em", "fonte", "preco_tipo")
IATA = re.compile(r"^[A-Z]{3}$")


def _erro(msg):
    raise SystemExit("entrada invalida: " + msg)


def _sanitizar(c):
    limpa = {k: c[k] for k in CAMPOS if k in c}
    rota = limpa.get("rota") or {}
    limpa["rota"] = {k: rota[k] for k in ("origens", "destinos", "origem_cotada",
                                          "destino_cotado") if k in rota}
    datas = limpa.get("datas") or {}
    limpa["datas"] = {k: datas[k] for k in ("ida", "volta", "flexivel") if k in datas}
    trechos = limpa.get("trechos")
    if isinstance(trechos, list):
        limpa["trechos"] = [
            {k: t[k] for k in ("sentido", "origem", "destino", "milhas_pp",
                               "milheiro", "milheiro_fonte", "milheiro_janela") if k in t}
            for t in trechos if isinstance(t, dict)]
    return limpa


def validar(doc):
    if not isinstance(doc, dict) or doc.get("schema") != 1:
        _erro("schema deve ser 1")
    cotacoes = doc.get("cotacoes")
    if not isinstance(cotacoes, list) or not cotacoes or len(cotacoes) > MAX_COTACOES:
        _erro("cotacoes: lista de 1 a %d itens" % MAX_COTACOES)
    agora = dt.datetime.now(dt.timezone.utc)
    vistos, saida = set(), []
    for bruta in cotacoes:
        if not isinstance(bruta, dict):
            _erro("cotacao nao e objeto")
        c = _sanitizar(bruta)
        h = c.get("card_hash") or ""
        if len(h) != 8 or any(ch not in "0123456789abcdef" for ch in h):
            _erro("card_hash invalido: %r" % h)
        if h in vistos:
            _erro("card_hash repetido: %s" % h)
        vistos.add(h)
        if c.get("status") not in STATUS:
            _erro("%s: status fora de %s" % (h, STATUS))
        # custo_rs_pp e PRECO DE CUSTO (milhas convertidas + taxa), nao preco
        # de venda ao cliente; o monitor/Claude aplica a margem da LF por cima.
        c["preco_tipo"] = "custo"
        if c.get("programa") not in PROGRAMAS:
            _erro("%s: programa fora de %s" % (h, PROGRAMAS))
        rota = c.get("rota") or {}
        for campo in ("origens", "destinos"):
            v = rota.get(campo)
            if not isinstance(v, list) or not v or not all(
                    isinstance(x, str) and IATA.match(x) for x in v):
                _erro("%s: rota.%s deve ser lista de codigos IATA" % (h, campo))
        for campo in ("origem_cotada", "destino_cotado"):
            v = rota.get(campo)
            if v is not None and not (isinstance(v, str) and IATA.match(v)):
                _erro("%s: rota.%s invalido" % (h, campo))
        for campo in ("cotado_em", "expira_em"):
            try:
                quando = dt.datetime.fromisoformat(str(c.get(campo)).replace("Z", "+00:00"))
            except ValueError:
                _erro("%s: %s nao e ISO 8601" % (h, campo))
            if quando.tzinfo is None:
                _erro("%s: %s sem fuso" % (h, campo))
            if campo == "cotado_em" and quando > agora + dt.timedelta(minutes=10):
                _erro("%s: cotado_em no futuro" % h)
            if campo == "expira_em" and quando <= agora:
                _erro("%s: cotacao ja expirada" % h)
        if c["status"] == "cotado":
            for campo, minimo in (("milhas_pp", 1), ("taxa_pp", 0), ("custo_rs_pp", 1)):
                v = c.get(campo)
                if not isinstance(v, (int, float)) or isinstance(v, bool) or v < minimo:
                    _erro("%s: %s obrigatorio >= %s quando status=cotado" % (h, campo, minimo))
            if not (c.get("datas") or {}).get("ida"):
                _erro("%s: datas.ida obrigatoria quando status=cotado" % h)
            trechos = c.get("trechos")
            if trechos is not None:
                if not isinstance(trechos, list) or not trechos or len(trechos) > 4:
                    _erro("%s: trechos deve ser lista de 1 a 4 itens" % h)
                for t in trechos:
                    if t.get("sentido") not in ("ida", "volta"):
                        _erro("%s: trecho.sentido fora de ida/volta" % h)
                    for campo in ("origem", "destino"):
                        if not (isinstance(t.get(campo), str) and IATA.match(t[campo])):
                            _erro("%s: trecho.%s invalido" % (h, campo))
                    for campo in ("milhas_pp", "milheiro"):
                        v = t.get(campo)
                        if not isinstance(v, (int, float)) or isinstance(v, bool) or v <= 0:
                            _erro("%s: trecho.%s obrigatorio > 0" % (h, campo))
        if "seats" in str(c.get("fonte")).lower():
            limite = (agora + dt.timedelta(days=DIAS_SEATS)).date().isoformat()
            datas = [str(d)[:10] for d in ((c.get("datas") or {}).get("ida"), (c.get("datas") or {}).get("volta")) if d]
            if any(d > limite for d in datas):
                _erro("%s: preco lido no seats.aero so entra para voo em ate %d dias; confirme no site do programa" % (h, DIAS_SEATS))
        saida.append(c)
    return saida


def gravar(doc):
    cotacoes = validar(doc)
    agora = dt.datetime.now(dt.timezone.utc)
    atual = {"schema": 1, "cotacoes": []}
    if os.path.exists(ARQUIVO):
        with open(ARQUIVO, encoding="utf-8") as f:
            atual = json.load(f)
    limite = agora - dt.timedelta(days=7)
    mapa = {}
    for c in atual.get("cotacoes", []):
        try:
            expira = dt.datetime.fromisoformat(str(c["expira_em"]).replace("Z", "+00:00"))
        except (KeyError, ValueError):
            continue
        if expira > limite:
            mapa[c["card_hash"]] = _sanitizar(c)
    for c in cotacoes:
        mapa[c["card_hash"]] = c
    saida = {"schema": 1, "atualizado_em": agora.isoformat(),
             "cotacoes": [mapa[h] for h in sorted(mapa)]}
    os.makedirs(os.path.dirname(ARQUIVO), exist_ok=True)
    with open(ARQUIVO, "w", encoding="utf-8") as f:
        json.dump(saida, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(json.dumps({"gravadas": len(cotacoes), "total_no_arquivo": len(mapa)}))


if __name__ == "__main__":
    acao, caminho = sys.argv[1], sys.argv[2]
    with open(caminho, encoding="utf-8") as f:
        documento = json.load(f)
    if acao == "validar":
        print("ok: %d cotacoes validas" % len(validar(documento)))
    elif acao == "gravar":
        gravar(documento)
    else:
        _erro("acao deve ser validar ou gravar")
