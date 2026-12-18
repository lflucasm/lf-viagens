"""Grava as cotacoes ao vivo de milhas do Muse no repo PUBLICO (ponte Muse -> monitor).

Entrada: JSON schema v1 via arquivo. Saida: dados/cotacoes-milhas-muse.json
(o workflow commita). O monitor_precos.py le esse arquivo, casa card_hash ->
card internamente (sha1(card)[:8]) e alerta o time no grupo.

Repo publico = sanitizacao estrita: so campos da allowlist abaixo entram no
arquivo. Nada de nome, telefone, conversa, id real do card/cotacao Volly,
valor cotado ou orcamento do cliente (o monitor ja tem isso no Supabase).
Campo fora da allowlist e descartado, nao gravado.

Por trecho (opcional, schema v1): `trechos` = lista de ida/volta, cada um com
as milhas por pessoa e o milheiro da faixa de 10k do conversor da LF para ESSAS
milhas (a extensao precifica cada trecho na propria faixa). Quando vem, a soma
das milhas tem que bater com milhas_pp e milhas x milheiro + taxa com custo_rs_pp:
    "trechos": [{"sentido": "ida", "origem": "NAT", "destino": "CGH",
                 "milhas_pp": 28600, "milheiro": 17.0, "milheiro_fonte": "faixa",
                 "milheiro_janela": "24h", "taxa_pp": 56.25, "voo": "G3 1234"}, ...]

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
PROGRAMAS = ("smiles", "latam", "azul")
MAX_COTACOES = 60
# Allowlist publica (schema v1 sanitizado). observacao/preco_cliente ficam fora.
CAMPOS = ("card_hash", "status", "programa", "tarifa", "rota", "datas",
          "passageiros", "milhas_pp", "taxa_pp", "custo_rs_pp", "milheiro",
          "milheiro_fonte", "milheiro_janela", "dentro_dos_limites", "voos",
          "cotado_em", "expira_em", "fonte", "trechos")
CAMPOS_TRECHO = ("sentido", "origem", "destino", "milhas_pp", "milheiro", "milheiro_fonte",
                 "milheiro_janela", "taxa_pp", "voo")
SENTIDOS = ("ida", "volta")
FONTES_MILHEIRO = ("faixa", "geral", "override")
JANELAS = ("24h", "7d", "30d")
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
    if "trechos" in limpa:
        t = limpa["trechos"]
        limpa["trechos"] = [{k: x[k] for k in CAMPOS_TRECHO if k in x} if isinstance(x, dict) else x
                            for x in t] if isinstance(t, list) else t
    return limpa


def _numero(v, minimo):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v >= minimo


def _validar_trechos(h, c):
    """Milhas e milheiro de cada trecho: faixa de 10k do conversor, passo de R$0,25."""
    trechos = c["trechos"]
    if not isinstance(trechos, list) or not 1 <= len(trechos) <= 4:
        _erro("%s: trechos deve ser lista de 1 a 4" % h)
    for t in trechos:
        if not isinstance(t, dict) or t.get("sentido") not in SENTIDOS:
            _erro("%s: trecho com sentido fora de %s" % (h, SENTIDOS))
        if not isinstance(t.get("milhas_pp"), int) or isinstance(t["milhas_pp"], bool) or t["milhas_pp"] < 1:
            _erro("%s: trecho %s sem milhas_pp inteiro" % (h, t["sentido"]))
        m = t.get("milheiro")
        if not _numero(m, 1) or m > 100 or abs(m * 4 - round(m * 4)) > 1e-6:
            _erro("%s: trecho %s com milheiro fora do passo de R$0,25 do conversor" % (h, t["sentido"]))
        if t.get("milheiro_fonte") not in FONTES_MILHEIRO:
            _erro("%s: trecho %s com milheiro_fonte fora de %s" % (h, t["sentido"], FONTES_MILHEIRO))
        if t.get("milheiro_janela", "24h") not in JANELAS:
            _erro("%s: trecho %s com milheiro_janela fora de %s" % (h, t["sentido"], JANELAS))
        for campo in ("origem", "destino"):
            if campo in t and not (isinstance(t[campo], str) and IATA.match(t[campo])):
                _erro("%s: trecho %s com %s invalido" % (h, t["sentido"], campo))
        if "taxa_pp" in t and not _numero(t["taxa_pp"], 0):
            _erro("%s: trecho %s com taxa_pp invalida" % (h, t["sentido"]))
        if "voo" in t and not (isinstance(t["voo"], str) and len(t["voo"]) <= 60):
            _erro("%s: trecho %s com voo invalido" % (h, t["sentido"]))
    if c.get("status") == "cotado":
        if sum(t["milhas_pp"] for t in trechos) != c["milhas_pp"]:
            _erro("%s: soma das milhas dos trechos != milhas_pp" % h)
        custo = sum(t["milhas_pp"] * t["milheiro"] / 1000 for t in trechos) + c["taxa_pp"]
        if abs(custo - c["custo_rs_pp"]) > 1:
            _erro("%s: milhas x milheiro dos trechos + taxa (R$%.2f) != custo_rs_pp" % (h, custo))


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
        if "trechos" in c:
            _validar_trechos(h, c)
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
