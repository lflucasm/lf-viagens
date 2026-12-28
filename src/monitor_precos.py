"""Monitor de preco dos cards em Monitoramento (milhas + tarifa pagante). Roda sozinho na nuvem a cada 30 min, em silencio (mensagem so em alerta e nos 4 resumos).

Divisao de trabalho (a IA interpreta, o codigo busca, compara e decide o alerta):
  1. contexto    -> por card: o que foi cotado (trechos, valor, passageiros) e a conversa do VollyChat desde a
                    vespera da criacao do card (compras antigas do mesmo cliente ficam de fora).
  2. interpretar -> a IA (OpenAI, como o Gestor) le essa conversa e devolve o PEDIDO:
                    aeroportos, datas/janela, passageiros, valor cotado por pessoa (o CRM as vezes guarda o
                    total de 2+ pessoas), limite de paradas/conexao (nada de conexao absurda que o cliente nao
                    aceitaria), orcamento, objecao. So chama a IA de novo quando a conversa ou a cotacao mudam.
  3. buscas      -> tarifa pagante no nosso site comprarviagem (comprarviagem.py: API sem navegador, compara ida e
                    volta na mesma cia x trechos separados, que podem misturar cias). Nacional: preco do site; Google
                    Voos (google_voos.py) so se o site nao responder. Internacional: preco sem a margem do site + Google,
                    fica o menor. Alerta com preco do site sai conferido no Google.
                    Milhas no seats.aero, ja em R$ (seats_aero.py, so nos resumos).
  4. avaliar     -> durante o dia SO manda alerta em 2 casos: queda brusca em relacao ao que cotamos, ou
                    entrou no orcamento do cliente. Preco acima do cotado nunca vira alerta. O resto fica quieto.
  5. resumos     -> 4 por dia (09h30, 13h30, 17h30, 20h30), detalhados: todos os cards, variacao vs cotado e
                    vs ontem, avisos de CRM, menor/maior preco do dia.
  Cards das outras fases de COLUNAS tambem sao checados: fora dos resumos, mesmas regras de alerta.
  6. entrega     -> grupo Monitoramento no WhatsApp (OpenWA), ou Telegram se o OpenWA falhar (mesmo canal do Gestor).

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
import comprarviagem
import crm_regras
import gestor_atendimento as ga
import seats_aero
import supabase_rest

TABELA = "monitor_precos"
ARQUIVO_MILHAS_MUSE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "dados",
                                   "cotacoes-milhas-muse.json")  # ponte gravar-cotacoes-milhas (repo publico)
URL_MILHAS_MUSE = "https://raw.githubusercontent.com/lflucasm/lf-viagens/main/dados/cotacoes-milhas-muse.json"
COLUNA = "Monitoramento"
# Tambem monitoradas, mas fora dos resumos: so entram nos alertas.
COLUNAS = (COLUNA, "Proposta Enviada", "Negociação", "Contato Agendado", "Follow-up · Reativação")
DIAS_CONVERSA = 120
MSGS = 200  # a conversa DESTA demanda inteira, nao so o fim: e la que o cliente diz datas, pax e o que nao aceita
# Conversa so a partir da vespera do dia em que o card foi criado: cliente recorrente tem historico de outras
# compras que so confunde a IA e gasta token. A vespera cobre o pedido que chega antes de o card ser aberto.
VESPERA = dt.timedelta(days=1)
# Alerta durante o dia (decisao de codigo, nao da IA): queda brusca = >= 10% ou >= R$ 250 por pessoa abaixo do
# cotado. Ja avisado, so avisa de novo se cair mais 5% abaixo do ultimo aviso.
QUEDA_PCT, QUEDA_RS, REPETE_PCT = 10.0, 250.0, 5.0
HISTORICO = 48  # observacoes guardadas por card (24h de checagens de 30 min)
DIAS_GUARDADOS = 4  # resumo por dia (primeiro/menor/maior/ultimo preco) para o "vs ontem"
# 4 resumos completos por dia: (chave, a partir de, tolera atraso ate, titulo). Cada um sai 1x por dia, na 1a rodada
# a partir do horario (meia hora depois das checagens 13h/17h do gestor, para nao chocar); passou da tolerancia (rodadas falhando) o resumo daquela faixa e pulado.
RESUMOS = (("abertura", dt.time(9, 30), dt.timedelta(hours=3, minutes=30), "☀️ *MONITORAMENTO · ABERTURA DO DIA*"),
           ("tarde", dt.time(13, 30), dt.timedelta(hours=2), "🌤️ *MONITORAMENTO · INÍCIO DA TARDE*"),
           ("fim_tarde", dt.time(17, 30), dt.timedelta(hours=2), "🌇 *MONITORAMENTO · FINAL DA TARDE*"),
           ("fechamento", dt.time(20, 30), dt.timedelta(hours=1), "🌙 *MONITORAMENTO · FECHAMENTO DO DIA*"))
MAX_DATAS_GOOGLE = 3
AVISO_CURTO = 160
# Nosso site (comprarviagem) e consultado no maximo a cada 2h por card, e sempre nos 4 resumos: menos buscas, sem
# chamar atencao (pedido do Lucas, 18/12). Entre uma e outra, as rodadas de 30 min reaproveitam o ultimo preco dele.
REFRESCO_SITE = dt.timedelta(hours=2)
# No site, no maximo 4 combinacoes (data x origem x destino) por card: 1o todas as datas no par principal, depois os
# outros aeroportos. Data sem combinacao vai so no Google.
MAX_COMBOS_SITE = 4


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


def _ler_milhas_muse():
    """Cotacoes ao vivo de milhas do Muse por card_hash ({} se indisponivel).

    Le dados/cotacoes-milhas-muse.json do checkout (repo publico, onde o
    workflow gravar-cotacoes-milhas commita); sem o arquivo local (repo
    privado), busca o mesmo JSON publico. O casamento card_hash -> card
    acontece aqui dentro: sha1(card)[:8], igual ao ler-monitoramento."""
    doc = None
    try:
        with open(ARQUIVO_MILHAS_MUSE, encoding="utf-8") as f:
            doc = json.load(f)
    except Exception:
        try:
            with urllib.request.urlopen(URL_MILHAS_MUSE, timeout=15) as r:
                doc = json.loads(r.read().decode())
        except Exception:
            return {}
    return {c["card_hash"]: c for c in (doc or {}).get("cotacoes", []) if c.get("card_hash")}


def _milhas_muse_fresca(mm):
    """Cotacao do Muse ainda valida (status cotado e dentro da validade)."""
    if not mm or mm.get("status") != "cotado" or not mm.get("custo_rs_pp"):
        return None
    try:
        expira = dt.datetime.fromisoformat(str(mm["expira_em"]).replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return None
    return mm if expira > dt.datetime.now(dt.timezone.utc) else None


def _fonte_muse(mm):
    """O preco que o Muse so viu no seats.aero pode ter horas: a mensagem nao chama de ao vivo."""
    return "Milhas no seats.aero (conferir na cia)" if "seats" in str(mm.get("fonte")).lower() else "Milhas ao vivo (Muse)"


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

    fichas, vistos = [], set()
    for p in v.crm_placements():
        coluna = titulos.get((p["funnel_id"], p["column_key"]))
        if coluna not in COLUNAS or p["quote_id"] not in cotacoes or p["quote_id"] in vistos:
            continue
        vistos.add(p["quote_id"])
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
            "card": cid, "coluna": coluna, "cliente": ga._completo(q.get("client_name")), "titulo": q.get("title"),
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
  com as cotadas). Preferencias e receios do cliente vao no `resumo`, nao aqui. Vazio se nada. UMA frase curta (ate
  20 palavras), comecando pelo que fazer (ex.: "Corrigir o card: está para 1 pessoa, o pedido é para 4").
- `orcamento_por_pessoa`: teto que o cliente disse, POR PESSOA (ex.: "ate 5 mil para os dois" = 2500). 0 se nao
  disse.
- `resumo`: 1 frase curta (ate 20 palavras) para o time: o que ele quer e a objecao (ex.: "quer ir em março, acha
  caro, alvo 5 mil")."""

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


def _nacional(p):
    return all(crm_regras.eh_brasileiro(a) for a in p["origens"] + p["destinos"])


def _datas(p):
    return [d for d in p["datas_google"][:MAX_DATAS_GOOGLE] if d.get("ida") and d["ida"] >= dt.date.today().isoformat()]


def _google(gv, p, d):
    """-> (voo mais barato que o cliente aceita na data `d` ou None, o Google respondeu?)."""
    voos = gv.buscar(p["origens"], p["destinos"], d["ida"], d.get("volta") or None)
    return min((v for v in voos if _cabe(v, p)), key=lambda v: v["valor"], default=None), bool(voos)


def _do_google(v, d):
    conex = ("direto" if not v["paradas"] else "%d parada%s %s" % (
        v["paradas"], "s" if v["paradas"] > 1 else "", "/".join(v["conexoes"])))
    return {"valor": v["valor"], "cia": v["cia"], "data": d["ida"], "volta": d.get("volta") or None,
            "origem": v.get("origem"), "voo": "%s saída %s, %s" % (v["cia"], v["saida"], conex), "fonte": "google"}


def _do_comprarviagem(o, d, nacional=True):
    i, v = o["ida"], o["volta"]
    if not v:
        voo = comprarviagem.descrever(i)
    elif o["junto"]:
        voo = "%s ida e volta (1 reserva): ida %s · volta %s" % (i["cia"], comprarviagem.descrever(i)[len(i["cia"]) + 1:],
                                                               comprarviagem.descrever(v)[len(v["cia"]) + 1:])
    else:
        voo = "trechos separados (2 reservas): ida %s %s · volta %s %s" % (
            comprarviagem.descrever(i), _rs(i["valor"]), comprarviagem.descrever(v), _rs(v["valor"]))
    return {"valor": o["valor"], "cia": i["cia"] if not v or v["cia"] == i["cia"] else "%s + %s" % (i["cia"], v["cia"]),
            "data": d["ida"], "volta": d.get("volta") or None, "origem": i["origem"], "voo": voo,
            "fonte": "comprarviagem", "sem_margem": not nacional}


def buscar_pagante(gv, p, cv=None):
    """-> (opcao mais barata que o cliente aceita ou None, alguma fonte respondeu?). Fonte principal: nosso site
    comprarviagem (sem bloqueio). Nacional: o Google so entra se o site nao responder naquela data. Internacional:
    o Google tambem busca (o site nao vende low-cost como JetSMART) e fica o menor. Sem resposta (bloqueio,
    lentidao) nao e o mesmo que "nao ha voo": o resumo diz qual."""
    melhor, respondeu = None, False
    datas = _datas(p)
    nacional = _nacional(p)
    pares = [(o, de) for o in p["origens"] for de in p["destinos"] if o != de]
    combos = [(par, d["ida"], d.get("volta") or None) for par in pares for d in datas][:MAX_COMBOS_SITE]
    if cv is not None:
        cv.antecipar([(o, de, ida, volta) for (o, de), ida, volta in combos])
    for d in datas:
        achados, ok_cv = [], False
        meus = [par for par, ida, volta in combos if (ida, volta) == (d["ida"], d.get("volta") or None)]
        if cv is not None and meus:
            o, ok_cv = cv.melhor(meus, d["ida"], d.get("volta") or None, lambda v: _cabe(v, p))
            achados.append(o and _do_comprarviagem(o, d, nacional))
        if not (nacional and ok_cv):
            v, ok_g = _google(gv, p, d)
            achados.append(v and _do_google(v, d))
            respondeu = respondeu or ok_g
        respondeu = respondeu or ok_cv
        for achado in filter(None, achados):
            if melhor is None or achado["valor"] < melhor["valor"]:
                melhor = achado
    return melhor, respondeu


def preco_recente(e, busca, agora, tipo):
    """Ultimo pagante do comprarviagem deste card, se tem menos de REFRESCO_SITE e a busca nao mudou; None = buscar."""
    ult = ((e.get("historico") or [{}])[-1].get("pagante")) or {}
    if tipo or ult.get("fonte") != "comprarviagem" or not ult.get("buscado_em") or ult.get("busca") != busca:
        return None
    if agora - dt.datetime.fromisoformat(ult["buscado_em"]) >= REFRESCO_SITE:
        return None
    return {k: v for k, v in ult.items() if k != "google"}  # a conferencia no Google vale so para o alerta daquela vez


def conferir_google(gv, p, pag):
    """Alerta com preco do comprarviagem: confere a mesma data no Google e mostra os dois no alerta (o site espelha a
    cia quase sempre, mas o grupo age em cima do alerta). Nao segura o alerta: o Google mistura OTA e passagens
    separadas e as vezes nao responde. -> valor do Google ou None se ele nao respondeu."""
    try:
        v, _ = _google(gv, p, {"ida": pag["data"], "volta": pag.get("volta")})
    except Exception as erro:
        print("conferencia no Google falhou (%s)" % type(erro).__name__)
        return None
    return v and v["valor"]


def buscar_milhas(p, chave_painel):
    """Programa mais barato em milhas por pessoa (ida + volta no MESMO programa), ja convertido em R$.
    Data alem do alcance da busca gratuita volta como {"fora_do_alcance": True}."""
    hoje = dt.date.today()
    limite = (hoje + dt.timedelta(days=seats_aero.DIAS_ALCANCE)).isoformat()
    ji, jv = p["janela_ida"], p["janela_volta"]
    janelas = [(p["origens"], p["destinos"], ji)]
    if jv.get("de"):
        janelas.append((p["destinos"], p["origens"], jv))
    if not ji.get("de") or ji.get("ate", "") < hoje.isoformat():
        return None
    if any(j["de"] > limite for _, _, j in janelas):
        return {"fora_do_alcance": True}
    kw = {"pax": p["passageiros"], "max_paradas": p["max_paradas"], "max_duracao_min": p["max_duracao_horas"] * 60}
    pernas = [seats_aero.melhores(seats_aero.buscar(o, d, max(j["de"], hoje.isoformat()), min(j["ate"], limite),
                                                    p["max_paradas"]), **kw) for o, d, j in janelas]
    try:
        seats_aero.converter([t for perna in pernas for t in perna.values()], chave_painel)
    except Exception as erro:
        print("aviso: conversao em reais falhou (%s)" % type(erro).__name__)
    return seats_aero.melhor_opcao(pernas[0], pernas[1] if len(pernas) > 1 else None)


def _descrever(p):
    datas = ", ".join("%s%s" % (d["ida"][8:10] + "/" + d["ida"][5:7],
                                " a " + d["volta"][8:10] + "/" + d["volta"][5:7] if d.get("volta") else "")
                      for d in p["datas_google"][:MAX_DATAS_GOOGLE] if d.get("ida"))
    return "%s→%s %s · %d pessoa%s · até %d parada(s), conexão até %gh" % (
        "/".join(p["origens"]), "/".join(p["destinos"]), datas or "?", p["passageiros"],
        "s" if p["passageiros"] != 1 else "", p["max_paradas"], p["max_conexao_horas"])


def _dm(iso):
    return "%s/%s" % (iso[8:10], iso[5:7])


def _trecho(p):
    """Rota, passageiros e datas como aparecem na mensagem (`_descrever` e a chave da busca, nao mudar o formato)."""
    datas = " ou ".join(_dm(d["ida"]) + (" a " + _dm(d["volta"]) if d.get("volta") else " (só ida)")
                        for d in p["datas_google"][:MAX_DATAS_GOOGLE] if d.get("ida"))
    return "🛫 *%s → %s* · %d pessoa%s\n📅 %s" % ("/".join(p["origens"]), "/".join(p["destinos"]), p["passageiros"],
                                                 "s" if p["passageiros"] != 1 else "", datas or "?")


def _variacao(antes, agora_):
    """(% , R$) de antes -> agora; None se faltar um dos dois."""
    if not antes or not agora_:
        return None
    return round((agora_ - antes) / antes * 100, 1), round(agora_ - antes, 2)


def _mil(n):
    return "{:,}".format(n).replace(",", ".")


def _brusca(base, valor, rs=QUEDA_RS):
    """Queda brusca de `base` para `valor`: >= QUEDA_PCT, ou >= `rs` em reais (milhas: so o percentual, rs=None)."""
    var = _variacao(base, valor)
    return bool(var and (var[0] <= -QUEDA_PCT or (rs and var[1] <= -rs)))


def _avisar(al, chave, valor, brusca):
    """Vale avisar? Queda brusca e (1a vez ou >= 5% abaixo do ultimo aviso). Saiu da queda = zera, para avisar
    de novo se ela voltar."""
    if not brusca:
        al.pop(chave, None)
        return False
    if chave in al and valor > al[chave] * (1 - REPETE_PCT / 100):
        return False
    al[chave] = valor
    return True


def avaliar(achado, ficha, e):
    """-> frases de ALERTA durante o dia (vazia = silencio). So codigo: a IA nao decide o que e relevante.
    So 2 motivos: pagante muito abaixo do que cotamos (so se a IA marcou `comparavel`: mesmo trecho, datas e
    passageiros), ou pagante dentro do orcamento do cliente (avisa ao entrar). Acima (ou igual) ao que cotamos
    nao e oportunidade, mesmo dentro do orcamento. Milhas: queda brusca contra a checagem mais antiga guardada
    (shortcut: nao temos milhas cotadas; ~24h de historico). Altas, quedas pequenas e avisos de CRM ficam so nos
    resumos. Atualiza e["alertado"] (anti-repeticao)."""
    frases, al = [], e.setdefault("alertado", {})
    hist = e.get("historico") or []
    anterior = hist[-1] if hist else {}
    pag = (achado.get("pagante") or {}).get("valor")
    enviado = ficha.get("valor_enviado_por_pax") if achado.get("comparavel") else None
    # Google/seats.aero falham de vez em quando: sem preco nesta rodada nao mexe no anti-repeticao
    if pag and _avisar(al, "pagante", pag, _brusca(enviado, pag)):
        frases.append("📉 *Queda brusca no pagante:* %s por pessoa (%+.0f%% vs o que enviamos, %s)" % (
            _rs(pag), _variacao(enviado, pag)[0], _rs(enviado)))
    if "orcamento" not in al and anterior.get("no_orcamento"):
        al["orcamento"] = True  # estado de antes desta regra: ja estava dentro, nao avisa de novo
    if no_orcamento(achado) and not al.get("orcamento"):
        al["orcamento"] = not (enviado and pag >= enviado)  # False: avisa quando ficar abaixo do cotado
        if al["orcamento"]:
            frases.append("🔥 *Entrou no orçamento do cliente*")
    elif pag and not no_orcamento(achado):
        al.pop("orcamento", None)
    mi = (achado.get("milhas") or {}).get("milhas")
    antigo = next((h for h in hist if (h.get("milhas") or {}).get("milhas")), None)
    mi_base = antigo["milhas"]["milhas"] if antigo else None
    mm = _milhas_muse_fresca(achado.get("milhas_muse"))
    if mm:
        preco = mm["custo_rs_pp"]
        orc = achado.get("orcamento")
        oportunidade = bool((orc and preco <= orc) or _brusca(enviado, preco)) and not (enviado and preco >= enviado)
        if _avisar(al, "milhas_muse", preco, oportunidade):
            frases.append("✈️ *%s:* %s por pessoa (%s milhas %s + %s de taxa)%s" % (
                _fonte_muse(mm), _rs(preco), _mil(mm["milhas_pp"]), mm.get("programa"), _rs(mm.get("taxa_pp") or 0),
                " · dentro do orçamento" if orc and preco <= orc else
                " · %+.0f%% vs o que enviamos" % _variacao(enviado, preco)[0] if enviado else ""))
    if mi and _avisar(al, "milhas", mi, _brusca(mi_base, mi, rs=None)):
        frases.append("📉 *Queda brusca em milhas:* %s → %s por pessoa (%s, %+.0f%% desde %s)" % (
            _mil(mi_base), _mil(mi), achado["milhas"].get("programa"), _variacao(mi_base, mi)[0],
            antigo["quando"][8:10] + "/" + antigo["quando"][5:7] + " " + antigo["quando"][11:16]))
    return frases


def no_orcamento(achado):
    """Pagante de hoje cabe no teto por pessoa que o cliente disse."""
    pag, orc = (achado.get("pagante") or {}).get("valor"), achado.get("orcamento")
    return bool(pag and orc and pag <= orc)


def _aeroporto(nome):
    """'Aeroporto Internacional de São Paulo/Guarulhos' -> 'São Paulo/Guarulhos'; IATA do seats.aero fica igual."""
    return re.sub(r"^(Aeroporto( Internacional)?( de| do| da)? )|( International)? Airport$", "", nome or "").strip()


def _atualizar_dia(e, hoje, hora, pag):
    """Guarda primeiro/menor/maior/ultimo pagante do dia (e DIAS_GUARDADOS dias) para os resumos."""
    dias = e.setdefault("dias", {})
    d = dias.setdefault(hoje, {})
    if pag:
        d.setdefault("primeiro", pag)
        d["ultimo"] = pag
        if "min" not in d or pag < d["min"]:
            d["min"], d["min_hora"] = pag, hora
        d["max"] = max(d.get("max", pag), pag)
    for k in sorted(dias)[:-DIAS_GUARDADOS]:
        del dias[k]


def _ontem(e, hoje):
    """Ultimo pagante do dia anterior mais recente guardado."""
    for k in sorted(e.get("dias") or {}, reverse=True):
        if k < hoje and e["dias"][k].get("ultimo"):
            return e["dias"][k]["ultimo"]
    return None


def _total(valor, pax):
    return "%d pessoas: %s" % (pax, _rs(valor * pax)) if pax > 1 else None


def _cab_milhas(custo, cliente, pax):
    """Primeiras linhas do bloco de milhas: quanto nos custa e por quanto vender."""
    return ["✈️ *COM MILHAS: %s* por pessoa (nosso custo)" % _rs(custo), _total(custo, pax),
            "👉 Preço para o cliente: %s por pessoa" % _rs(cliente) if (cliente or 0) > custo else None]


def _linha_milhas(m, pax):
    if not m:
        return None
    if m.get("fora_do_alcance"):
        return "✈️ *COM MILHAS:* data além dos %d dias que a busca gratuita alcança" % seats_aero.DIAS_ALCANCE
    milhas = "%s milhas %s + taxas, por pessoa" % (_mil(m["milhas"]), str(m.get("programa")).title())
    if m.get("reais"):
        linhas = _cab_milhas(m["reais"], m.get("cliente"), pax) + [milhas]
    else:
        linhas = ["✈️ *COM MILHAS:* sem milheiro para converter em R$", milhas]
    datas = [("Ida", m["data"])] + ([("Volta", m["volta"])] if m.get("volta") else [])
    voos = m["voo"].split(" / ") if m.get("voo") else []
    for i, (trecho, data) in enumerate(datas):
        linhas.append("• %s %s%s%s" % (trecho, _dm(data),
                                       " saindo de %s" % m["origem"] if not i and m.get("origem") else "",
                                       ": voos %s" % voos[i] if len(voos) == len(datas) else ""))
    h = m.get("idade_h") or 0
    linhas.append("_Visto no seats.aero há %s: confirmar na cia antes de oferecer_" % (
        "%d dias" % (h // 24) if h >= 48 else "%dh" % h))
    return "\n".join(x for x in linhas if x)


def _linha_milhas_muse(mm, pax):
    mm = _milhas_muse_fresca(mm)
    if not mm:
        return None
    datas = (mm.get("datas") or {})
    quando = _dm(datas["ida"]) if datas.get("ida") else "?"
    if datas.get("volta"):
        quando += " a " + _dm(datas["volta"])
    cotado = str(mm.get("cotado_em") or "")[11:16]
    linhas = _cab_milhas(mm["custo_rs_pp"], None, pax) + [
        "%s milhas %s + %s de taxa, por pessoa" % (_mil(mm["milhas_pp"]), str(mm.get("programa")).title(),
                                                  _rs(mm.get("taxa_pp") or 0)),
        "Datas: %s" % quando, "_%s%s_" % (_fonte_muse(mm), " · cotado às %s" % cotado if cotado else "")]
    return "\n".join(x for x in linhas if x)


def _linhas_pagante(pg, pax):
    # `voo` chega numa linha so ("Cia ida e volta (1 reserva): ida 22:55 direto · volta ..."): vira frases por trecho
    ida, volta = (" " + _dm(pg[k]) if pg.get(k) else "" for k in ("data", "volta"))
    voo = (pg.get("voo") or "").replace("trechos separados (2 reservas)", "⚠️ Ida e volta em 2 reservas separadas")
    voo = voo.replace(" ida e volta (1 reserva)", " · ida e volta na mesma reserva")
    voo = voo.replace(": ida ", "\n• Ida%s: " % ida).replace(" · volta ", "\n• Volta%s: " % volta)
    voo = re.sub(r"\b(\d\d:\d\d) (?=direto|\d+ parada)", r"sai \1, ", voo)
    voo = re.sub(r"(paradas?) (?=[A-ZÀ-Ú])", r"\1 em ", voo)
    fonte = "Google Voos" if pg.get("fonte") == "google" else pg.get("fonte")
    if fonte and "google" in pg:
        fonte += " · no Google: %s" % _rs(pg["google"]) if pg["google"] else " · Google não respondeu"
    linhas = ["💵 *EM DINHEIRO: %s* por pessoa" % _rs(pg["valor"]), _total(pg["valor"], pax),
              "⚠️ Sem a nossa margem: somar antes de passar ao cliente" if pg.get("sem_margem") else None,
              "Saindo de %s" % _aeroporto(pg["origem"]) if pg.get("origem") else None, voo or None,
              "_Fonte: %s_" % fonte if fonte else None]
    return [x for x in linhas if x]


def _mais_barato(ach):
    """Frase de comparacao dinheiro x milhas, ou None. Compara na mesma base: sem margem x custo, senao x preco."""
    pg, mm, m = ach.get("pagante"), _milhas_muse_fresca(ach.get("milhas_muse")), ach.get("milhas") or {}
    if not pg:
        return None
    milhas = mm["custo_rs_pp"] if mm else m.get("reais") if pg.get("sem_margem") else m.get("cliente") or m.get("reais")
    if not milhas or round(milhas) == round(pg["valor"]):
        return None
    return "⚖️ *Mais barato hoje: %s* (%s a menos por pessoa)" % (
        "em dinheiro" if pg["valor"] < milhas else "com milhas", _rs(abs(milhas - pg["valor"])))


def _bloco(c, destaque, atendentes, historico=()):
    """Bloco de um cliente, do mais urgente ao detalhe (WhatsApp: *negrito*, _italico_): quem, oportunidade,
    `destaque` (alerta/pendencia), viagem, pagante, milhas, `historico` e quem e o cliente."""
    f, ach = c["ficha"], c["achado"]
    pax = ach.get("passageiros") or f.get("passageiros") or 1
    quem = [f["responsavel"]] if f.get("responsavel") else list(atendentes)
    linhas = ["", "━━━━━━━━━━━━", "👤 *%s*%s" % (f["cliente"], " · %s" % f["titulo"] if f.get("titulo") else "")]
    if f.get("coluna", COLUNA) != COLUNA:
        linhas.append("📌 *Etapa no CRM:* %s" % f["coluna"])
    if quem:
        linhas.append("🙋 *Quem verifica:* %s" % " ".join("@" + q for q in quem))
    pg, orc = ach.get("pagante"), ach.get("orcamento")
    if no_orcamento(ach):
        linhas += ["", "🔥 *ATENÇÃO MÁXIMA: OPORTUNIDADE REAL DE VENDA*",
                   "Cabe no orçamento: %s × %d = *%s* (cliente pediu até %s)" % (
                       _rs(pg["valor"]), pax, _rs(pg["valor"] * pax), _rs(orc * pax))]
    elif pg and orc:
        linhas += ["", "🎯 *Orçamento:* %s por pessoa · hoje está %s acima" % (_rs(orc), _rs(pg["valor"] - orc))]
    destaque = [x for x in destaque if not x.startswith("🔥")]
    if destaque:
        linhas += [""] + destaque
    linhas += ["", ach.get("trecho") or "🛫 %s" % ach.get("busca", "?")]
    comparacao = _mais_barato(ach)
    if comparacao:
        linhas += ["", comparacao]
    if pg:
        linhas += [""] + _linhas_pagante(pg, pax)
    elif ach.get("monitorar"):
        limites = " (%s)" % ach["limites"] if ach.get("limites") else ""
        linhas += ["", "💵 *EM DINHEIRO:* %s" % ("nenhum voo dentro do que o cliente aceita" + limites if ach.get("google_ok")
                                             else "a busca não respondeu nesta checagem")]
    linha = _linha_milhas_muse(ach.get("milhas_muse"), pax) or _linha_milhas(ach.get("milhas"), pax)
    if linha:
        linhas += ["", linha]
    if historico:
        linhas += [""] + list(historico)
    if ach.get("leitura"):
        linhas += ["", "📝 *Cliente:* %s" % ach["leitura"]]
    return linhas


def mensagem(alertas, atendentes=()):
    """Alerta durante o dia: so os cards que dispararam."""
    linhas = ["🚨 *ALERTA DE PREÇO*"]
    for a in alertas:
        linhas += _bloco(a, a["frases"], atendentes)
    return "\n".join(linhas)


def _vs(rotulo, antes, agora_):
    var = _variacao(antes, agora_)
    if not var:
        return None
    pct = round(abs(var[0]))
    como = "%s %d%%" % ("caiu" if var[1] < 0 else "subiu", pct) if pct else "igual"
    return "%s: *%s* (era %s)" % (rotulo, como, _rs(antes))


def resumo(cartoes, tipo, agora, atendentes=()):
    """Resumo completo (tipo = chave de RESUMOS), todos os cards. A abertura compara com ontem; os demais mostram
    como o dia andou ate agora."""
    hoje = agora.date().isoformat()
    cab = next(r[3] for r in RESUMOS if r[0] == tipo)
    linhas = [cab + " · " + agora.strftime("%d/%m"),
              "%d cliente%s monitorado%s" % (len(cartoes), "s" if len(cartoes) != 1 else "", "s" if len(cartoes) != 1 else "")]
    # indice no topo: quem olhar o grupo sabe em quem mexer sem ler todos os blocos
    for rotulo, filtro in (("🔥 *Dentro do orçamento", no_orcamento), ("⚠️ *Com pendência", lambda a: a.get("aviso"))):
        nomes = [c["ficha"]["cliente"] for c in cartoes if filtro(c["achado"])]
        if nomes:
            linhas.append("%s (%d):* %s" % (rotulo, len(nomes), ", ".join(nomes)))
    for c in sorted(cartoes, key=lambda c: not no_orcamento(c["achado"])):  # oportunidade primeiro
        f, ach, e = c["ficha"], c["achado"], c["e"]
        pag = (ach.get("pagante") or {}).get("valor")
        enviado = f.get("valor_enviado_por_pax") if ach.get("comparavel") else None
        historico = [_vs("📊 Desde a cotação", enviado, pag)]
        if tipo == "abertura":
            historico.append(_vs("📅 Desde ontem", _ontem(e, hoje), pag))
        else:
            d = (e.get("dias") or {}).get(hoje) or {}
            if d.get("min") and d["min"] < d["max"]:
                historico.append("📈 Hoje variou de %s (menor, %s) a %s" % (_rs(d["min"]), d["min_hora"], _rs(d["max"])))
        destaque = ["⚠️ *Resolver:* %s" % ach["aviso"]] if ach.get("aviso") else []
        destaque += [x for x in c.get("frases") or [] if "milhas" in x.lower()]  # milhas so nos resumos/alertas
        linhas += _bloco(c, destaque, atendentes, [x for x in historico if x])
    return "\n".join(linhas)


def resumo_devido(diario, agora):
    """Chave do resumo que esta na hora (ainda nao enviado hoje, dentro da tolerancia) ou None."""
    hoje = agora.date().isoformat()
    for chave, desde, tolera, _ in RESUMOS:
        inicio = dt.datetime.combine(agora.date(), desde, tzinfo=agora.tzinfo)
        if inicio <= agora < inicio + tolera and diario.get(chave) != hoje:
            return chave
    return None


def rodar(plano=False, agora=None, forcar=None):
    from google_voos import GoogleVoos
    agora = agora or dt.datetime.now(ga.BRT)
    try:
        estado = _ler_estado()
    except Exception as e:
        if not plano:
            raise
        print("aviso: sem estado (%s) - plano segue como 1a checagem" % e)
        estado = {}
    milhas_muse = _ler_milhas_muse()
    # Monitoramento primeiro: o tempo do comprarviagem por rodada e limitado, e os resumos sao dessa coluna
    fichas = sorted(contexto(agora), key=lambda f: COLUNAS.index(f["coluna"]))
    alertas, cartoes, mexidos = [], [], []
    diario = estado.setdefault("_diario", {})  # dia em que a abertura / o fechamento ja foram enviados
    hoje, hora = agora.date().isoformat(), agora.strftime("%H:%M")
    tipo = resumo_devido(diario, agora) if forcar is None else forcar
    with GoogleVoos() as gv, comprarviagem.ComprarViagem() as cv:
        for f in fichas:
            cid = f["card"]
            e = estado.setdefault(cid, {"historico": []})
            assinatura = _assinatura(f)
            versao = hashlib.sha1(PROMPT.encode()).hexdigest()[:8]  # regra nova no prompt = reinterpreta
            if e.get("assinatura") != assinatura or e.get("prompt", versao) != versao or not e.get("pedido"):
                novo = interpretar(f, agora.date().isoformat())
                if e.get("assinatura") == assinatura and (e.get("pedido") or {}).get("aviso") and novo["aviso"] \
                        and len(e["pedido"]["aviso"]) <= AVISO_CURTO:  # aviso antigo longo da lugar ao novo, curto
                    novo["aviso"] = e["pedido"]["aviso"]  # so a regra mudou: o aviso de antes nao volta ao grupo
                e["pedido"], e["assinatura"] = novo, assinatura
            e["prompt"] = versao
            p = e["pedido"]
            if p.get("valor_cotado_por_pessoa"):
                f["valor_enviado_por_pax"] = p["valor_cotado_por_pessoa"]
            achado = {"card": cid, "busca": _descrever(p), "trecho": _trecho(p), "comparavel": p["comparavel"],
                      "limites": "até %d parada(s), conexão até %gh" % (p["max_paradas"], p["max_conexao_horas"]),
                      "leitura": p["resumo"], "aviso": p["aviso"] or None, "pagante": None, "milhas": None,
                      "orcamento": p.get("orcamento_por_pessoa") or None, "passageiros": p["passageiros"],
                      "monitorar": p["monitorar"], "milhas_muse": milhas_muse.get(hashlib.sha1(str(cid).encode()).hexdigest()[:8])}
            if p["monitorar"]:
                recente = preco_recente(e, achado["busca"], agora, tipo if f["coluna"] == COLUNA else None)  # as outras nao saem no resumo
                if recente:
                    achado["pagante"], achado["google_ok"] = recente, True
                else:
                    try:
                        achado["pagante"], achado["google_ok"] = buscar_pagante(gv, p, cv)
                    except Exception as erro:
                        print("card %s: busca do pagante falhou (%s)" % (cid, type(erro).__name__))
                    if (achado["pagante"] or {}).get("fonte") == "comprarviagem":
                        achado["pagante"].update(buscado_em=agora.isoformat(timespec="minutes"), busca=achado["busca"])
                if tipo and f["coluna"] == COLUNA:  # milhas so nos 4 resumos: o dado do seats.aero e cache e nao muda a cada 30 min
                    try:
                        achado["milhas"] = buscar_milhas(p, config.supabase_web_service_key)
                    except Exception as erro:
                        print("card %s: seats.aero falhou (%s)" % (cid, type(erro).__name__))
            hist = e["historico"]
            frases = avaliar(achado, f, e)
            if f["coluna"] == COLUNA:
                cartoes.append({"ficha": f, "achado": achado, "e": e, "frases": frases})
            if frases and (achado["pagante"] or {}).get("fonte") == "comprarviagem":
                achado["pagante"]["google"] = conferir_google(gv, p, achado["pagante"])
            e["coluna"] = f["coluna"]  # o ler-monitoramento expoe: fila do Muse cobre todas as COLUNAS
            if frases:
                e["ultimo_alerta_em"] = agora.isoformat(timespec="minutes")
                alertas.append({"ficha": f, "achado": achado, "frases": frases})
            _atualizar_dia(e, hoje, hora, (achado["pagante"] or {}).get("valor"))
            hist.append({"quando": agora.isoformat(timespec="minutes"), "busca": achado["busca"],
                         "milhas": achado["milhas"], "pagante": achado["pagante"], "aviso": achado["aviso"],
                         "no_orcamento": no_orcamento(achado)})
            del hist[:-HISTORICO]
            mexidos.append(cid)
    # so numeros passam no log do repo publico (sitecustomize): cards, com pagante, com milhas, com milhas em R$
    for n in (len(fichas), sum(1 for c in mexidos if estado[c]["historico"][-1]["pagante"]),
              sum(1 for c in mexidos if (estado[c]["historico"][-1]["milhas"] or {}).get("milhas")),
              sum(1 for c in mexidos if (estado[c]["historico"][-1]["milhas"] or {}).get("reais")),
              sum(1 for c in mexidos if (estado[c]["historico"][-1]["pagante"] or {}).get("fonte") == "comprarviagem"),
              cv.buscas, cv.falhas, cv.vazias):  # + pagantes do comprarviagem, buscas no site, falhas, vazias
        print(n)
    if tipo:  # o resumo cobre os alertas de Monitoramento; os das outras etapas saem junto, em mensagem propria
        alertas = [a for a in alertas if a["ficha"]["coluna"] != COLUNA]
    textos = [resumo(cartoes, tipo, agora, ga.ATENDENTES)] if tipo else []
    if alertas:
        textos.append(mensagem(alertas, ga.ATENDENTES))
    texto = "\n\n".join(textos) or None
    if plano:
        print(texto or "Silencio: nada de queda brusca nem de orçamento (%d cards checados)." % len(fichas))
        return texto
    _gravar_estado(estado, mexidos)  # grava antes de enviar: se o envio falhar, a proxima rodada nao repete o alerta
    if texto:
        canal, erro = ga.entregar(textos)
        print("enviado: %s" % canal if canal else "ERRO no envio: %s" % erro)
        if not canal:
            sys.exit(3)  # resumo nao marcado como enviado: a proxima rodada (30 min) tenta de novo
        if tipo:
            diario[tipo] = hoje
            _gravar_estado(estado, ["_diario"])
    else:
        print("Silencio: nada de queda brusca nem de orçamento (%d cards checados)." % len(fichas))
    return texto


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("acao", choices=("contexto", "rodar"))
    ap.add_argument("--plano", action="store_true", help="so imprime a mensagem, nao envia nem grava")
    ap.add_argument("--resumo", choices=[r[0] for r in RESUMOS], help="com --plano: mostra esse resumo")
    args = ap.parse_args()
    if args.acao == "contexto":
        json.dump(contexto(), sys.stdout, ensure_ascii=False, separators=(",", ":"))
    else:
        rodar(plano=args.plano, forcar=args.resumo if args.plano else None)


if __name__ == "__main__":
    main()
