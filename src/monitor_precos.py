"""Monitor de preco dos cards em Monitoramento (milhas + tarifa pagante). Roda sozinho na nuvem de hora em hora.

Divisao de trabalho (a IA interpreta, o codigo busca, compara e decide o alerta):
  1. contexto    -> por card: o que foi cotado (trechos, valor, passageiros) e a conversa do VollyChat desde a
                    vespera da criacao do card (compras antigas do mesmo cliente ficam de fora).
  2. interpretar -> a IA (OpenAI, como o Gestor) le essa conversa e devolve o PEDIDO:
                    aeroportos, datas/janela, passageiros, valor cotado por pessoa (o CRM as vezes guarda o
                    total de 2+ pessoas), limite de paradas/conexao (nada de conexao absurda que o cliente nao
                    aceitaria), orcamento, objecao. So chama a IA de novo quando a conversa ou a cotacao mudam.
  3. buscas      -> tarifa pagante no Google Voos (google_voos.py) e milhas no seats.aero (seats_aero.py).
  4. avaliar     -> compara com a checagem anterior e com o valor enviado; so alerta mudanca relevante.
  5. entrega     -> grupo do time no WhatsApp (OpenWA), ou Telegram se o OpenWA falhar (mesmo canal do Gestor).

Estado (historico de precos + pedido interpretado) na tabela monitor_precos do Supabase do painel.

Uso:
    python3 src/monitor_precos.py rodar --plano   # imprime a mensagem, nao envia nem grava
    python3 src/monitor_precos.py rodar
    python3 src/monitor_precos.py contexto        # o que a IA le (dados de cliente: nao rodar no Actions)
"""

import argparse
import collections
import datetime as dt
import hashlib
import json
import os
import re
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import config
from volly import Volly
from volly_chat import VollyChat
import gestor_atendimento as ga
import seats_aero
import supabase_rest

TABELA = "monitor_precos"
COLUNA = "Monitoramento"
DIAS_CONVERSA = 120
MSGS = 200  # a conversa DESTA demanda inteira, nao so o fim: e la que o cliente diz datas, pax e o que nao aceita
# Conversa so a partir da vespera do dia em que o card foi criado: cliente recorrente tem historico de outras
# compras que so confunde a IA e gasta token. A vespera cobre o pedido que chega antes de o card ser aberto.
VESPERA = dt.timedelta(days=1)
# Mudanca relevante (decisao de codigo, nao da IA): queda >= 5% ou >= R$ 150 por pessoa; alta >= 10%.
QUEDA_PCT, QUEDA_RS, ALTA_PCT = 5.0, 150.0, 10.0
HISTORICO = 20  # observacoes guardadas por card
MAX_DATAS_GOOGLE = 3


def _rs(v):
    return "R$ {:,.0f}".format(v).replace(",", ".")


def _trechos(segs):
    return [{"data": str(s.get("date"))[:10], "hora": s.get("time"), "de": s.get("departureAirport"),
             "para": s.get("arrivalAirport"), "cia": s.get("airline"), "voo": s.get("flightNumber") or None}
            for s in segs or [] if s.get("departureAirport")]


def _ler_estado():
    linhas = supabase_rest.select(config.supabase_web_url, config.supabase_web_service_key, TABELA,
                                  {"select": "card,estado"})
    return {l["card"]: l["estado"] for l in linhas}


def _gravar_estado(estado, cards):
    agora = dt.datetime.now(dt.timezone.utc).isoformat()
    supabase_rest.upsert(config.supabase_web_url, config.supabase_web_service_key, TABELA,
                         [{"card": c, "estado": estado[c], "atualizado_em": agora} for c in cards if c in estado],
                         on_conflict="card")


def _dono(responsavel_crm, papeis):
    """Quem e marcado: o responsavel do card no CRM se for atendente; senao (card no nome do Lucas) o atendente
    que mais falou na conversa desta demanda; None = ninguem claro, a mensagem marca o time todo."""
    dono = ga._responsavel(responsavel_crm) if responsavel_crm else None
    if dono:
        return dono
    falas = collections.Counter(ga._responsavel(x[7:-1]) for x in papeis
                                if x.startswith("EQUIPE(") and x not in ("EQUIPE(celular)", "EQUIPE(ex-membro)"))
    falas.pop(None, None)
    return falas.most_common(1)[0][0] if falas else None


def contexto(agora=None):
    agora = agora or dt.datetime.now(ga.BRT)
    v = Volly()
    titulos = {(c["funnel_id"], c["column_key"]): c["title"] for c in v.crm_colunas()}
    cotacoes = {c["id"]: c for c in v.crm_cotacoes()}
    fone_do_cliente = {c["id"]: ga._fone(c.get("phone")) for c in v.clientes()}
    vc = VollyChat(config)
    nomes = ga._nomes_membros(vc)
    conversa_do_fone = {}
    for c in vc.conversas(so_abertas=False, desde=(agora - dt.timedelta(days=DIAS_CONVERSA)).isoformat()):
        ct = c.get("contacts") or {}
        if not ct.get("is_group") and ga._fone(ct.get("phone")):
            conversa_do_fone.setdefault(ga._fone(ct.get("phone")), c["id"])  # ja vem da mais recente

    fichas = []
    for p in v.crm_placements():
        if titulos.get((p["funnel_id"], p["column_key"])) != COLUNA or p["quote_id"] not in cotacoes:
            continue
        q = cotacoes[p["quote_id"]]
        f = q.get("flights") or {}
        pax = (f.get("cost") or {}).get("cpfQuantity") or 1
        valor = f.get("value") or q.get("total_value")
        entrou = ga._ts(p.get("stage_entered_at"))
        conv = conversa_do_fone.get(fone_do_cliente.get(q.get("client_id")) or "-")
        criado = ga._ts(q.get("created_at"))
        desde = (criado.astimezone(ga.BRT).replace(hour=0, minute=0, second=0, microsecond=0) - VESPERA).isoformat() if criado else None
        msgs = vc.ultimas_mensagens(conv, n=MSGS, desde=desde) if conv else []
        cid = q["id"][:8]
        fichas.append({
            "card": cid, "cliente": ga._completo(q.get("client_name")), "titulo": q.get("title"),
            "responsavel": _dono(q.get("responsible_name"), [ga._papel(m, nomes) for m in msgs]),
            "dias_em_monitoramento": (agora - entrou).days if entrou else None,
            "passageiros": pax, "valor_enviado_total": valor,
            "valor_enviado_por_pax": round(valor / pax, 2) if valor else None,
            "ida": _trechos(f.get("outbound")), "volta": _trechos(f.get("return")),
            "conversa": ["%s %s: %s" % (ga._ts(m["created_at"]).astimezone(ga.BRT).strftime("%d/%m"), ga._papel(m, nomes),
                                        (m.get("body") or "[%s]" % (m.get("media_type") or "midia"))[:300].replace("\n", " "))
                         for m in msgs if ga._papel(m, nomes) != "AUTOMACAO"],
        })
    return fichas


PROMPT = """Voce e o analista de precos da LF Viagens (agencia de passagens). O cliente abaixo esta na coluna
Monitoramento do CRM: ja recebeu cotacao e estamos de olho no preco para voltar a falar com ele quando ficar bom.
Leia toda a conversa desta demanda (ela comeca na vespera da criacao do card) e o que foi cotado, e diga o que
monitorar.

Regras:
- Aeroportos em codigo IATA. Pode listar mais de um por ponta so se o cliente aceita (ex.: GRU e CGH).
- Datas: as que o cliente quer. `datas_google`: ate 3 combinacoes (ida, volta) mais provaveis de fechar a venda;
  volta "" se for so ida. `janela_ida`/`janela_volta`: faixa de datas aceitas (maximo 30 dias; igual a data
  quando ele nao e flexivel; volta vazia se for so ida). Datas no futuro, formato AAAA-MM-DD.
- Passageiros: quantas pessoas viajam (bebe de colo nao conta).
- `valor_cotado_por_pessoa`: o valor que o CLIENTE recebeu, por pessoa. Confira na conversa se o valor do CRM e o
  total do grupo ou por pessoa (ex.: "R$ 3.698 para os dois" = 1849 por pessoa). 0 se nao houve valor.
- Limites: `max_paradas` e `max_conexao_horas` (maior espera numa conexao) e `max_duracao_horas` (ida, porta a
  porta) que o cliente aceitaria. Sem nada dito, use o bom senso do trecho: domestico 1 parada, conexao ate 4h,
  duracao ate 8h; internacional 1 parada, conexao ate 8h. Nunca proponha conexao de madrugada inteira se o
  cliente reclamou disso.
- `comparavel`: true so se o que vamos monitorar e o mesmo trecho, datas e passageiros do que foi cotado.
- `monitorar`: false se nao faz sentido buscar (ja comprou, desistiu, falta destino/data). Explique em `aviso`.
- `aviso`: so algo que o time precisa AGIR (ex.: card sem cotacao, cliente ja comprou, datas da conversa nao batem
  com as cotadas). Preferencias e receios do cliente vao no `resumo`, nao aqui. Vazio se nada.
- `orcamento_por_pessoa`: teto que o cliente disse, POR PESSOA (ex.: "ate 5 mil para os dois" = 2500). 0 se nao
  disse.
- `resumo`: 1 frase para o time: o que ele quer, orcamento e objecao (ex.: "quer ir em marco, acha caro, alvo 5 mil")."""

SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["monitorar", "origens", "destinos", "datas_google", "janela_ida", "janela_volta", "passageiros",
                 "valor_cotado_por_pessoa", "max_paradas", "max_conexao_horas", "max_duracao_horas",
                 "orcamento_por_pessoa", "comparavel", "aviso", "resumo"],
    "properties": {
        "monitorar": {"type": "boolean"},
        "origens": {"type": "array", "items": {"type": "string"}},
        "destinos": {"type": "array", "items": {"type": "string"}},
        "datas_google": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["ida", "volta"],
            "properties": {"ida": {"type": "string"}, "volta": {"type": "string"}}}},
        "janela_ida": {"type": "object", "additionalProperties": False, "required": ["de", "ate"],
                       "properties": {"de": {"type": "string"}, "ate": {"type": "string"}}},
        "janela_volta": {"type": "object", "additionalProperties": False, "required": ["de", "ate"],
                         "properties": {"de": {"type": "string"}, "ate": {"type": "string"}}},
        "passageiros": {"type": "integer"},
        "valor_cotado_por_pessoa": {"type": "number"},
        "max_paradas": {"type": "integer"},
        "max_conexao_horas": {"type": "number"},
        "max_duracao_horas": {"type": "number"},
        "orcamento_por_pessoa": {"type": "number"},
        "comparavel": {"type": "boolean"},
        "aviso": {"type": "string"},
        "resumo": {"type": "string"},
    },
}


def _assinatura(ficha):
    """Muda quando a conversa ou a cotacao mudam: so entao vale pagar a IA de novo."""
    base = {k: ficha.get(k) for k in ("titulo", "passageiros", "valor_enviado_total", "ida", "volta", "conversa")}
    return hashlib.sha1(json.dumps(base, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def interpretar(ficha, hoje):
    dados = {k: ficha.get(k) for k in ("titulo", "passageiros", "valor_enviado_total", "ida", "volta", "conversa")}
    corpo = json.dumps({
        "model": os.environ.get("OPENAI_MODEL_MONITOR") or os.environ.get("OPENAI_MODEL") or "gpt-6-luna",
        "messages": [{"role": "system", "content": PROMPT},
                     {"role": "user", "content": "Hoje: %s.\nCARD:\n%s" % (hoje, json.dumps(dados, ensure_ascii=False))}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "pedido", "strict": True, "schema": SCHEMA}},
    }).encode()
    req = urllib.request.Request("https://api.openai.com/v1/chat/completions", data=corpo, headers={
        "Authorization": "Bearer " + config.openai_key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(json.loads(r.read().decode())["choices"][0]["message"]["content"])


def _cabe(v, p):
    """Voo do Google dentro do que o cliente aceita."""
    return (v["paradas"] <= p["max_paradas"]
            and v["maior_conexao_min"] <= p["max_conexao_horas"] * 60
            and (v["duracao_min"] or 0) <= p["max_duracao_horas"] * 60)


def buscar_pagante(gv, p):
    melhor = None
    for d in p["datas_google"][:MAX_DATAS_GOOGLE]:
        if not d.get("ida") or d["ida"] < dt.date.today().isoformat():
            continue
        for v in gv.buscar(p["origens"], p["destinos"], d["ida"], d.get("volta") or None):
            if _cabe(v, p) and (melhor is None or v["valor"] < melhor["valor"]):
                melhor = dict(v, data=d["ida"], volta=d.get("volta") or None)
    if not melhor:
        return None
    conex = ("direto" if not melhor["paradas"] else "%d parada%s %s" % (
        melhor["paradas"], "s" if melhor["paradas"] > 1 else "", "/".join(melhor["conexoes"])))
    return {"valor": melhor["valor"], "cia": melhor["cia"], "data": melhor["data"], "volta": melhor["volta"],
            "origem": melhor.get("origem"),
            "voo": "%s saída %s, %s" % (melhor["cia"], melhor["saida"], conex)}


def buscar_milhas(p, chave):
    """Programa mais barato em milhas por pessoa (ida + volta no MESMO programa)."""
    hoje = dt.date.today().isoformat()
    kw = {"pax": p["passageiros"], "max_paradas": p["max_paradas"], "max_duracao_min": p["max_duracao_horas"] * 60}
    ji, jv = p["janela_ida"], p["janela_volta"]
    if not ji.get("de") or ji.get("ate", "") < hoje:
        return None
    ida = seats_aero.melhores(seats_aero.buscar(p["origens"], p["destinos"], max(ji["de"], hoje), ji["ate"], chave), **kw)
    volta = None
    if jv.get("de"):
        volta = seats_aero.melhores(seats_aero.buscar(p["destinos"], p["origens"], max(jv["de"], hoje), jv["ate"], chave), **kw)
    opcoes = []
    for prog, t in ida.items():
        if volta is not None and prog not in volta:
            continue
        v = (volta or {}).get(prog)
        opcoes.append({"programa": prog, "milhas": t["milhas"] + (v["milhas"] if v else 0),
                       "taxas": round(t["taxas"] + (v["taxas"] if v else 0), 2),
                       "data": t["data"], "origem": t.get("origem"), "voo": " / ".join(x["voo"] for x in (t, v) if x and x.get("voo"))})
    return min(opcoes, key=lambda o: o["milhas"]) if opcoes else None


def _descrever(p):
    datas = ", ".join("%s%s" % (d["ida"][8:10] + "/" + d["ida"][5:7],
                                " a " + d["volta"][8:10] + "/" + d["volta"][5:7] if d.get("volta") else "")
                      for d in p["datas_google"][:MAX_DATAS_GOOGLE] if d.get("ida"))
    return "%s→%s %s · %d pessoa%s · até %d parada(s), conexão até %gh" % (
        "/".join(p["origens"]), "/".join(p["destinos"]), datas or "?", p["passageiros"],
        "s" if p["passageiros"] != 1 else "", p["max_paradas"], p["max_conexao_horas"])


def _variacao(antes, agora_):
    """(% , R$) de antes -> agora; None se faltar um dos dois."""
    if not antes or not agora_:
        return None
    return round((agora_ - antes) / antes * 100, 1), round(agora_ - antes, 2)


def _relevante(var):
    if not var:
        return None
    pct, rs = var
    if pct <= -QUEDA_PCT or rs <= -QUEDA_RS:
        return "queda"
    if pct >= ALTA_PCT:
        return "alta"
    return None


def _mil(n):
    return "{:,}".format(n).replace(",", ".")


def avaliar(achado, ficha, anterior):
    """-> lista de frases de alerta (vazia = nada relevante). So codigo: a IA nao decide o que e relevante.
    Pagante: compara com a checagem anterior; na 1a checagem, com o valor enviado ao cliente - mas so se a IA
    marcou a busca como `comparavel` (mesmo trecho, datas e passageiros do que foi cotado)."""
    frases = []
    pag = (achado.get("pagante") or {}).get("valor")
    pag_ant = ((anterior or {}).get("pagante") or {}).get("valor")
    enviado = (ficha or {}).get("valor_enviado_por_pax") if achado.get("comparavel") else None
    base, contra = (pag_ant, "última checagem") if pag_ant else (enviado, "o que enviamos")
    tipo = _relevante(_variacao(base, pag))
    if tipo:
        pct, _ = _variacao(base, pag)
        frases.append("%s *Pagante %s:* %s por pessoa (%+.0f%% vs %s, %s)" % (
            "📉" if tipo == "queda" else "📈", "caiu" if tipo == "queda" else "subiu", _rs(pag), pct, contra, _rs(base)))
    if pag and enviado and pag_ant and pag < enviado <= pag_ant:
        frases.append("🎯 *Abaixo do que enviamos:* o pagante cruzou os %s por pessoa" % _rs(enviado))
    if no_orcamento(achado) and not (anterior or {}).get("no_orcamento"):  # avisa quando entra no orcamento
        frases.append("🔥 *Entrou no orçamento do cliente*")
    mi = (achado.get("milhas") or {}).get("milhas")
    mi_ant = ((anterior or {}).get("milhas") or {}).get("milhas")
    tipo = _relevante(_variacao(mi_ant, mi))
    if tipo:
        pct, _ = _variacao(mi_ant, mi)
        frases.append("%s *Milhas %s:* %s → %s por pessoa (%s, %+.0f%%)" % (
            "📉" if tipo == "queda" else "📈", "caíram" if tipo == "queda" else "subiram", _mil(mi_ant), _mil(mi),
            achado["milhas"].get("programa"), pct))
    if achado.get("aviso") and achado["aviso"] != (anterior or {}).get("aviso"):  # aviso igual nao repete toda hora
        frases.append("⚠️ *Atenção:* %s" % achado["aviso"])
    return frases


def no_orcamento(achado):
    """Pagante de hoje cabe no teto por pessoa que o cliente disse."""
    pag, orc = (achado.get("pagante") or {}).get("valor"), achado.get("orcamento")
    return bool(pag and orc and pag <= orc)


def _aeroporto(nome):
    """'Aeroporto Internacional de São Paulo/Guarulhos' -> 'São Paulo/Guarulhos'; IATA do seats.aero fica igual."""
    return re.sub(r"^(Aeroporto( Internacional)?( de| do| da)? )|( International)? Airport$", "", nome or "").strip()


def mensagem(alertas, atendentes=()):
    """Um bloco por cliente, topicos com emoji + negrito (WhatsApp: *negrito*)."""
    linhas = ["🔭 *MONITORAMENTO DE PREÇOS*"]
    for a in alertas:
        f, ach = a["ficha"], a["achado"]
        pax = ach.get("passageiros") or f.get("passageiros") or 1
        quem = [f["responsavel"]] if f.get("responsavel") else list(atendentes)
        linhas += ["", "━━━━━━━━━━━━", "👤 *%s*%s" % (f["cliente"], " · %s" % f["titulo"] if f.get("titulo") else "")]
        if quem:
            linhas.append("🙋 *Quem verifica:* %s" % " ".join("@" + q for q in quem))
        pg = ach.get("pagante")
        if no_orcamento(ach):
            linhas += ["", "🔥 *ATENÇÃO MÁXIMA: OPORTUNIDADE REAL DE VENDA*",
                       "Cabe no orçamento: %s × %d = *%s* (cliente pediu até %s)" % (
                           _rs(pg["valor"]), pax, _rs(pg["valor"] * pax), _rs(ach["orcamento"] * pax))]
        linhas += ["", "🔎 *Busca:* %s" % ach.get("busca", "?")]
        linhas += [x for x in a["frases"] if not x.startswith("🔥")]
        if pg:
            linhas.append("💵 *Pagante hoje:* %s por pessoa%s%s%s · %s" % (
                _rs(pg["valor"]), " ida e volta" if pg.get("volta") else "",
                " (total %s para %d)" % (_rs(pg["valor"] * pax), pax) if pax > 1 else "",
                " · saindo de *%s*" % _aeroporto(pg["origem"]) if pg.get("origem") else "", pg.get("voo") or ""))
        m = ach.get("milhas")
        if m and m.get("milhas"):
            linhas.append("✈️ *Milhas hoje:* %s %s + %s taxas por pessoa%s%s" % (
                _mil(m["milhas"]), m.get("programa"), _rs(m.get("taxas") or 0),
                " · saindo de *%s*" % m["origem"] if m.get("origem") else "", " (%s)" % m["voo"] if m.get("voo") else ""))
        if ach.get("leitura"):
            linhas.append("🧠 *Contexto:* %s" % ach["leitura"])
    return "\n".join(linhas)


def rodar(plano=False, agora=None):
    from google_voos import GoogleVoos
    agora = agora or dt.datetime.now(ga.BRT)
    try:
        estado = _ler_estado()
    except Exception as e:
        if not plano:
            raise
        print("aviso: sem estado (%s) - plano segue como 1a checagem" % e)
        estado = {}
    fichas = contexto(agora)
    chave = seats_aero.chave()
    alertas, mexidos = [], []
    with GoogleVoos() as gv:
        for f in fichas:
            cid = f["card"]
            e = estado.setdefault(cid, {"historico": []})
            assinatura = _assinatura(f)
            versao = hashlib.sha1(PROMPT.encode()).hexdigest()[:8]  # regra nova no prompt = reinterpreta
            if e.get("assinatura") != assinatura or e.get("prompt", versao) != versao or not e.get("pedido"):
                novo = interpretar(f, agora.date().isoformat())
                if e.get("assinatura") == assinatura and (e.get("pedido") or {}).get("aviso") and novo["aviso"]:
                    novo["aviso"] = e["pedido"]["aviso"]  # so a regra mudou: o aviso de antes nao volta ao grupo
                e["pedido"], e["assinatura"] = novo, assinatura
            e["prompt"] = versao
            p = e["pedido"]
            if p.get("valor_cotado_por_pessoa"):
                f["valor_enviado_por_pax"] = p["valor_cotado_por_pessoa"]
            achado = {"card": cid, "busca": _descrever(p), "comparavel": p["comparavel"],
                      "leitura": p["resumo"], "aviso": p["aviso"] or None, "pagante": None, "milhas": None,
                      "orcamento": p.get("orcamento_por_pessoa") or None, "passageiros": p["passageiros"]}
            if p["monitorar"]:
                try:
                    achado["pagante"] = buscar_pagante(gv, p)
                except Exception as erro:
                    print("card %s: Google falhou (%s)" % (cid, type(erro).__name__))
                if chave:
                    try:
                        achado["milhas"] = buscar_milhas(p, chave)
                    except Exception as erro:
                        print("card %s: seats.aero falhou (%s)" % (cid, type(erro).__name__))
            hist = e["historico"]
            frases = avaliar(achado, f, hist[-1] if hist else None)
            if frases:
                alertas.append({"ficha": f, "achado": achado, "frases": frases})
            hist.append({"quando": agora.isoformat(timespec="minutes"), "busca": achado["busca"],
                         "milhas": achado["milhas"], "pagante": achado["pagante"], "aviso": achado["aviso"],
                         "no_orcamento": no_orcamento(achado)})
            del hist[:-HISTORICO]
            mexidos.append(cid)
    # so numeros passam no log do repo publico (sitecustomize): cards checados, com pagante, com milhas
    for n in (len(fichas), sum(1 for c in mexidos if estado[c]["historico"][-1]["pagante"]),
              sum(1 for c in mexidos if estado[c]["historico"][-1]["milhas"])):
        print(n)
    if not chave:
        print("aviso: sem SEATS_AERO_API_KEY - rodada so com tarifa pagante")
    texto = mensagem(alertas, ga.ATENDENTES) if alertas else None
    if plano:
        print(texto or "Nada relevante mudou (%d cards checados)." % len(fichas))
        return texto
    _gravar_estado(estado, mexidos)  # grava antes de enviar: se o envio falhar, a proxima rodada nao repete a mesma queda
    if texto:
        canal, erro = ga.entregar([texto])
        print("enviado: %s" % canal if canal else "ERRO no envio: %s" % erro)
        if not canal:
            sys.exit(3)
    else:
        print("Nada relevante mudou (%d cards checados)." % len(fichas))
    return texto


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("acao", choices=("contexto", "rodar"))
    ap.add_argument("--plano", action="store_true", help="so imprime a mensagem, nao envia nem grava")
    args = ap.parse_args()
    if args.acao == "contexto":
        json.dump(contexto(), sys.stdout, ensure_ascii=False, separators=(",", ":"))
    else:
        rodar(plano=args.plano)


if __name__ == "__main__":
    main()
