"""Gestor de atendimento: briefing das 08h, checagem das 13h30 (sem IA) e resumo das 20h30 (seg-sab) pro time.

Le o CRM da Volly (src/volly.py) e o VollyChat (src/volly_chat.py), monta uma
ficha por lead aberto (coluna, dias parado, follow-up, conversa recente),
manda pra OpenAI junto com o playbook (docs/atendimento/gestor/playbook.md) e
entrega a mensagem pronta no grupo do time no WhatsApp (OpenWA) - ou no
Telegram, enquanto o OpenWA nao esta no ar.

Cada rodada fica em `gestor_atendimento` (Supabase do painel). No sabado as
20h30 a rodada e "semanal": as previsoes de lead quente da semana sao
conferidas contra o que aconteceu no CRM, e a IA reescreve os `aprendizados`
que entram em todas as rodadas seguintes. E assim que o agente evolui.

Os workflows rodam num repositorio PUBLICO (logs abertos): dentro do GitHub
Actions o script nao imprime nada de cliente, so contagens.

Uso:
    python3 src/gestor_atendimento.py --dados             # so o JSON coletado
    python3 src/gestor_atendimento.py --plano             # chama a IA, imprime, nao envia
    python3 src/gestor_atendimento.py                     # envia + grava (turno pela hora)
    python3 src/gestor_atendimento.py --turno noite --semanal
"""

import argparse
import datetime as dt
import html
import json
import os
import re
import sys
import urllib.request
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import config
from volly import Volly
from volly_chat import VollyChat, ErroVollyChat
import alertas
import gestao as g
import revisao_luna
import supabase_rest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLAYBOOK = os.path.join(RAIZ, "docs", "atendimento", "gestor", "playbook.md")
BRT = dt.timezone(dt.timedelta(hours=-3))
TABELA = "gestor_atendimento"
FUNIS_VENDA = ("Funil Comercial", "Recuperação de Venda")
FINAIS = ("ganho", "perdido", "recuperado")
# Motivos de perda em que o cliente nao quer mais ou ja comprou: nao vira follow-up (o CRM cria o follow-up
# da Recuperacao sozinho ao perder o card, entao sem este filtro "Desistiu da viagem" voltava pro briefing).
PERDA_DEFINITIVA = ("desistiu", "comprou direto", "comprou com", "usou milhas")
FOLLOWUP_FEITO = ("completed", "dismissed", "done")
TAGS_FORA = ("operadora", "interno", "não atender", "nao atender", "milhas")
HORAS_CHAT = 72          # janela de conversa lida
MSGS_POR_CONVERSA = 12   # ultimas mensagens de cada conversa que vao pra IA
NO_ACTIONS = bool(os.environ.get("GITHUB_ACTIONS"))
# Nome dos membros do VollyChat que estao sem display_name: GESTOR_APELIDOS no
# .env / secret do Actions, "<8 1os do user_id>=Nome,..." (fora do codigo: o
# repo do Actions e publico). Com display_name cadastrado, ele passa na frente.
APELIDOS = dict(x.split("=", 1) for x in (config.gestor_apelidos or "").split(",") if "=" in x)
# Primeiros nomes de quem saiu da equipe (GESTOR_EX_EQUIPE, separados por virgula; fora do
# codigo pelo mesmo motivo): nao recebem bloco nem tarefa, e os cards deles ficam sem dono.
EX_EQUIPE = {x.strip().lower() for x in (config.gestor_ex_equipe or "").split(",") if x.strip()}
# Quem pode receber cliente (GESTOR_ATENDENTES, "Nome,Nome"; o dono nao assume atendimento, entao fica de fora).
# So eles entram no equilibrio de carga e nas sugestoes de "quem assume". Vazio = sem equilibrio.
ATENDENTES = [x.strip() for x in (config.gestor_atendentes or "").split(",") if x.strip()]
COLUNAS_MOVEIS = ("Follow-Up", "Monitoramento", "Recuperação", "Perdido Recente")
# Pos-venda (remarcacao, check-in, assento, reembolso...) e do dono do negocio (GESTOR_POS_VENDA, primeiro nome):
# o bloco 🛎️ e gerado aqui, em codigo, e nunca vira tarefa de atendente. O sinal vem das etiquetas do VollyChat.
POS_VENDA_DONO = (config.gestor_pos_venda or "").strip()
PV_ETAPAS = ("checkup", "viagem próxima", "viagem proxima", "em viagem", "aguardando feedback")
PV_TIPOS = {"pv remarcação": "Remarcação", "pv check-in": "Check-in", "pv assento": "Assento", "pv reembolso": "Reembolso",
            "pv bagagem": "Bagagem", "pv outros": "Outro", "pós-venda": "Outro",
            "alteração de voo": "Remarcação", "cancelamento/reembolso": "Reembolso"}  # as 2 ultimas ja existiam
PV_ACAO = {"Remarcação": "tratar a alteração com a companhia e confirmar a nova data com o cliente",
           "Check-in": "fazer o check-in e enviar o cartão de embarque",
           "Assento": "marcar o assento e confirmar com o cliente",
           "Reembolso": "abrir o pedido na companhia e dar o prazo ao cliente",
           "Bagagem": "contratar a bagagem e confirmar o valor",
           "Outro": "ver o pedido e responder"}
# Avisos que a Volly manda pro celular do proprio time: conversa com isso nao e de cliente.
AVISO_INTERNO = ("🎯 *Novo lead no CRM*", "⏰ *Cliente esperando resposta")


# --- helpers ---------------------------------------------------------

def _ts(s):
    if not s:
        return None
    try:
        d = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


def _fone(s):
    """Ultimos 8 digitos: casa com e sem o 9 e com/sem DDI."""
    d = re.sub(r"\D", "", s or "")
    return d[-8:] if len(d) >= 8 else ""


def _primeiro(nome):
    return (nome or "").strip().split(" ")[0] or "?"


def _horas(desde, agora):
    return round((agora - desde).total_seconds() / 3600, 1) if desde else None


def _papel(m, nomes):
    """nomes = user_id -> primeiro nome dos membros do chat. Autor fora da
    lista e a automacao do CRM; sem autor e mensagem mandada do celular."""
    if m.get("is_internal_note"):
        return "NOTA"
    if m.get("direction") == "in":
        return "CLIENTE"
    if (m.get("body") or "").startswith("*Luna*"):
        return "LUNA"
    autor = m.get("author_user_id")
    if not autor:
        return "EQUIPE(celular)"
    if autor not in nomes:
        return "AUTOMACAO"
    return "EQUIPE(ex-membro)" if nomes[autor].lower() in EX_EQUIPE else "EQUIPE(%s)" % nomes[autor]


def tipos_pos_venda(tags):
    """Etiquetas da conversa -> tipos de pos-venda, na ordem de PV_TIPOS ([] = nao e pos-venda)."""
    achados = {PV_TIPOS[t.lower()] for t in tags if t.lower() in PV_TIPOS}
    return [t for t in PV_ACAO if t in achados]


def proximo_embarque(flights, agora):
    """flights da cotacao (outbound/return com date + time locais) -> (proxima saida, ultima saida, cia, localizador).
    Datas sem hora valida contam como 00:00. Sem trecho = (None, None, None, None)."""
    trechos = []
    for seg in ((flights or {}).get("outbound") or []) + ((flights or {}).get("return") or []):
        try:
            d = dt.datetime.fromisoformat(str(seg.get("date"))[:10] + "T" + (seg.get("time") or "00:00")).replace(tzinfo=BRT)
        except (ValueError, AttributeError):
            continue
        trechos.append((d, seg.get("airline"), seg.get("locator")))
    if not trechos:
        return None, None, None, None
    trechos.sort(key=lambda x: x[0])
    futuros = [x for x in trechos if x[0] >= agora]
    prox = futuros[0] if futuros else None
    return (prox[0] if prox else None), trechos[-1][0], (prox or trechos[-1])[1], (prox or trechos[-1])[2]


def _tags(conversa):
    return [((t.get("tags") or {}).get("name") or "") for t in conversa.get("conversation_tags") or []]


# --- CRM -------------------------------------------------------------

def situacao_dos_cards(placements, funis):
    """id curto da cotacao -> 'fechou' | 'perdeu' | 'aberto (<coluna>)'.
    Uma cotacao pode estar no Comercial (perdido) e na Recuperacao ao mesmo
    tempo: ganho/recuperado em qualquer funil vale venda."""
    cols = defaultdict(set)
    for p in placements:
        if funis.get(p.get("funnel_id")) in FUNIS_VENDA:
            cols[p["quote_id"][:8]].add(p["column_key"])
    out = {}
    for q, cs in cols.items():
        if cs & {"ganho", "recuperado"}:
            out[q] = "fechou"
        elif cs <= {"perdido", "perdido_recente"}:
            out[q] = "perdeu"
        else:
            out[q] = "aberto (%s)" % ", ".join(sorted(cs - {"perdido"}))
    return out


def perda_definitiva(motivo, nota=None):
    """Motivo (ou observacao) de perda que encerra o assunto: nao ha o que retomar."""
    t = ("%s %s" % (motivo or "", nota or "")).lower()
    return any(k in t for k in PERDA_DEFINITIVA)


def _acionavel(c):
    """Card que vira tarefa no briefing: Perdido Recente so conta com follow-up vencido ou de hoje."""
    return c["coluna"] != "Perdido Recente" or (c.get("followup") or "").startswith(("atrasado", "hoje"))


SECOES = (("fechar", "💰 *Fechar hoje*"), ("followups", "🔁 *Follow-ups*"), ("novas", "🆕 *Novas cotações*"),
          ("monitoramento", "👀 *Monitoramento*"), ("demais", "🧹 *Atualizar o CRM*"))
SECOES_IA = ("fechar", "followups", "novas", "monitoramento", "demais", "aguardar", "ignorar")
POR_SECAO = 3  # clientes com acao escrita por secao; o resto vai na linha "Na fila" da propria secao


def secao_do_card(c):
    """Secao pela coluna do CRM (o codigo decide; a IA so pode subir para 'fechar' ou mandar para 'demais'/'aguardar')."""
    if c["coluna"] == "Emissão":
        return "fechar"
    if c.get("esperando_h"):
        return "followups"
    if c["coluna"] in ("Aguardando Atendimento", "Em Cotação"):
        return "novas"
    return "monitoramento" if c["coluna"] == "Monitoramento" else "followups"


def unir_por_cliente(cards):
    """Mesmo cliente com 2+ cards abertos aparece 1 vez: fica o acionavel da secao mais urgente; os outros saem do dict."""
    rank = {s: i for i, (s, _) in enumerate(SECOES)}
    grupos = defaultdict(list)
    for k, c in cards.items():
        grupos[c.get("client_id") or k].append(k)
    for ks in grupos.values():
        if len(ks) > 1:
            ks.sort(key=lambda k: (not _acionavel(cards[k]), rank[secao_do_card(cards[k])], -float(cards[k].get("valor") or 0)))
            cards[ks[0]]["cards_do_cliente"] = len(ks)
            for k in ks[1:]:
                del cards[k]


def equilibrar(cards, atendentes):
    """SUGERE passar cards parados (follow-up, monitoramento, recuperacao) de quem tem mais tarefas para quem
    tem menos, ate a diferenca ser de 1. So marca `puxar_por` no card: o responsavel segue o do CRM e o
    agente nunca muda nada la (quem concordar puxa o card e troca o responsavel no CRM).
    Cotacao, proposta e emissao ficam com quem tem o contexto. Deterministico: o mais antigo na coluna
    primeiro. Devolve [{"de","para","qtd"}]."""
    pool = [a for a in atendentes if a.lower() not in EX_EQUIPE]
    if len(pool) < 2:
        return []
    carga = {a: [c for c in cards.values() if c.get("responsavel") == a and _acionavel(c)] for a in pool}
    feitos = defaultdict(int)
    while True:
        maior = max(pool, key=lambda a: len(carga[a]))
        menor = min(pool, key=lambda a: len(carga[a]))
        moveis = [c for c in carga[maior] if c["coluna"] in COLUNAS_MOVEIS]
        if len(carga[maior]) - len(carga[menor]) <= 1 or not moveis:
            break
        c = max(moveis, key=lambda x: x.get("dias_na_coluna") or 0)
        carga[maior].remove(c)
        carga[menor].append(c)
        c["puxar_por"] = menor
        feitos[(maior, menor)] += 1
    return [{"de": de, "para": para, "qtd": q} for (de, para), q in feitos.items()]


def coletar_crm(agora, desde):
    v = Volly()
    funis = {f["id"]: f["name"] for f in v.crm_funis()}
    titulos = {(c["funnel_id"], c["column_key"]): c["title"] for c in v.crm_colunas()}
    cotacoes = {c["id"]: c for c in v.crm_cotacoes()}
    placements = v.crm_placements()
    clientes = v.clientes()
    emissoes = v.emissoes(inicio=desde.astimezone(BRT).date().isoformat())
    motivos = {m["id"]: m["label"] for m in v.crm_motivos_perda()}

    hoje = agora.astimezone(BRT).date().isoformat()
    followup = {}
    for f in v.crm_followups():
        if (f.get("status") or "").lower() in FOLLOWUP_FEITO or not f.get("followup_date"):
            continue
        d = str(f["followup_date"])[:10]
        atual = followup.get(f["quote_id"])
        if atual is None or d < atual:
            followup[f["quote_id"]] = d

    cards, mov = {}, {"aprovados": [], "perdidos": [], "cards_novos": [], "emissoes": []}
    pos_venda = {}  # client_id -> card do funil Pos-Venda que precisa de atencao agora
    for p in placements:
        funil = funis.get(p.get("funnel_id"))
        q = cotacoes.get(p["quote_id"])
        if funil == "Pós-Venda" and q:
            etapa = titulos.get((p["funnel_id"], p["column_key"]), p["column_key"])
            prox, ultima, cia, loc = proximo_embarque(q.get("flights"), agora)
            dias = (prox - agora).total_seconds() / 86400 if prox else None
            viajando = bool(prox and ultima and ultima >= agora and p["column_key"] == "em_viagem")
            if any(etapa.lower().startswith(e) for e in PV_ETAPAS) or (dias is not None and dias <= 7):
                pos_venda[q.get("client_id") or q["id"]] = {
                    "id": q["id"][:8], "cliente": _primeiro(q.get("client_name")), "titulo": q.get("title"),
                    "etapa": etapa, "embarque": prox.strftime("%d/%m %H:%M") if prox else None,
                    "dias_para_embarque": round(dias, 1) if dias is not None else None, "viajando": viajando,
                    "companhia": cia, "localizador": loc}
        if funil not in FUNIS_VENDA or not q:
            continue
        col = p["column_key"]
        entrou = _ts(p.get("stage_entered_at")) or _ts(p.get("created_at"))
        resumo = {"id": q["id"][:8], "cliente": _primeiro(q.get("client_name")),
                  "titulo": q.get("title"), "valor": q.get("total_value"),
                  # ex-equipe e quem nao atende (o dono) nao ficam com card: vira "Sem dono"
                  "responsavel": _primeiro(q.get("responsible_name")) if q.get("responsible_name")
                  and _primeiro(q.get("responsible_name")).lower() not in EX_EQUIPE
                  and (not ATENDENTES or _primeiro(q.get("responsible_name")) in ATENDENTES) else None}
        if entrou and entrou >= desde and col == "ganho":
            mov["aprovados"].append(resumo)
        if entrou and entrou >= desde and col == "perdido":
            mov["perdidos"].append(dict(resumo, motivo=motivos.get(q.get("lost_reason_id")),
                                        obs=(q.get("lost_reason_note") or None)))
        criado = _ts(p.get("created_at"))
        if funil == "Funil Comercial" and criado and criado >= desde:
            mov["cards_novos"].append(resumo)
        if col in FINAIS or (col == "perdido_recente" and (not entrou or (agora - entrou).days > 15)):
            continue
        motivo = motivos.get(q.get("lost_reason_id"))
        if perda_definitiva(motivo, q.get("lost_reason_note")):
            continue  # card perdido porque desistiu/comprou fora: segue na Recuperacao, mas nao e tarefa de ninguem
        fu = followup.get(q["id"])
        cards[q["id"]] = dict(resumo, client_id=q.get("client_id"), funil=funil,
                              coluna=titulos.get((p["funnel_id"], col), col),
                              dias_na_coluna=(agora - entrou).days if entrou else None,
                              horas_na_coluna=int((agora - entrou).total_seconds() // 3600) if entrou else None,
                              ultima_atividade=(q.get("last_activity_at") or "")[:10] or None,
                              motivo_perda=motivo, obs_perda=q.get("lost_reason_note") or None,
                              followup=None if not fu else (
                                  "atrasado desde %s" % fu if fu < hoje else
                                  "hoje" if fu == hoje else "agendado %s" % fu))

    perfis = {p["id"]: _primeiro(p.get("full_name")) for p in v.equipe_perfis()}
    for e in emissoes:
        if g._venda_real(e):
            mov["emissoes"].append({"data": e.get("emission_date"), "venda": e.get("sale_value"),
                                    "lucro": e.get("profit"), "emissor": perfis.get(e.get("emissor_id"))})

    fone_cliente = {}
    for c in clientes:
        f = _fone(c.get("phone"))
        if f:
            fone_cliente[f] = c["id"]
    return cards, mov, fone_cliente, situacao_dos_cards(placements, funis), pos_venda


# --- chat ------------------------------------------------------------

def followup_da_luna(lead, max_tentativas):
    """Linha de `proactive_leads` (status active) -> o que a Luna vai fazer e quando."""
    motivo = (lead.get("last_reason") or "").strip()
    quem = ("cliente pediu" if lead.get("next_contact_asked_by_customer") and "atendente" not in motivo
            else "atendente agendou" if "atendente" in motivo else "Luna decidiu")
    prox = _ts(lead.get("next_contact_at"))
    return {"proximo_contato": prox.astimezone(BRT).strftime("%d/%m %H:%M") if prox else None,
            "tentativa": "%d de %s" % ((lead.get("attempts") or 0) + 1, max_tentativas or "?"),
            "quem_agendou": quem, "motivo": motivo[:160]}


def metricas_time(msgs_por_conv, nomes):
    """Por quem respondeu: mensagens enviadas e tempo ate responder o cliente
    (do 1o 'in' sem resposta ate o 1o 'out' seguinte). Inclui madrugada -
    e indicio, nao cronometro."""
    acc = defaultdict(lambda: [0, 0, 0.0])
    for ms in msgs_por_conv.values():
        pendente = None
        for m in ms:
            p = _papel(m, nomes)
            if p in ("NOTA", "AUTOMACAO", "EQUIPE(ex-membro)"):
                continue
            t = _ts(m.get("created_at"))
            if p == "CLIENTE":
                pendente = pendente or t
                continue
            a = acc[p]
            a[0] += 1
            if pendente and t:
                a[1] += 1
                a[2] += (t - pendente).total_seconds() / 60
                pendente = None
    return {k: {"msgs_enviadas": a[0], "respostas": a[1],
                "resposta_media_min": round(a[2] / a[1]) if a[1] else None} for k, a in acc.items()}


def historico_antigo(vc, agora, cards, fone_cliente, nomes):
    """Card acionavel sem conversa nas ultimas 72h: puxa as ultimas mensagens do chat
    do cliente. Sem isso o agente manda retomar quem ja disse 'desisti' ha mais de 3 dias."""
    faltam = {cid: c for cid, c in cards.items() if "conversa" not in c and _acionavel(c) and c.get("client_id")}
    if not faltam:
        return
    fone_de = {cli: f for f, cli in fone_cliente.items()}
    por_fone = {}
    for c in vc.conversas(so_abertas=False):  # vem da mais recente p/ a mais antiga: a 1a do telefone vale
        f = _fone((c.get("contacts") or {}).get("phone"))
        if f and not (c.get("contacts") or {}).get("is_group") and not any(t.lower() in TAGS_FORA for t in _tags(c)):
            por_fone.setdefault(f, c["id"])
    alvo = {cid: por_fone.get(fone_de.get(c["client_id"])) for cid, c in faltam.items()}
    for cid, conv in alvo.items():
        ms = vc.ultimas_mensagens(conv, 8) if conv else []
        if ms:
            faltam[cid]["conversa"] = ["%s %s: %s" % (_ts(m["created_at"]).astimezone(BRT).strftime("%d/%m/%y %H:%M"), _papel(m, nomes),
                                                      (m.get("body") or "[%s]" % (m.get("media_type") or "mídia"))[:220])
                                       for m in ms]


def coletar_chat(agora, desde, cards, fone_cliente, pos_venda=None):
    vc = VollyChat(config)
    nomes = {m["user_id"]: _primeiro(m.get("display_name")) if m.get("display_name")
             else APELIDOS.get(m["user_id"][:8], "membro " + m["user_id"][:4]) for m in vc.memberships()}
    janela = (agora - dt.timedelta(hours=HORAS_CHAT)).isoformat()
    convs = [c for c in vc.conversas(so_abertas=False, desde=janela)
             if not (c.get("contacts") or {}).get("is_group")
             and not any(t.lower() in TAGS_FORA for t in _tags(c))]
    msgs = defaultdict(list)
    for m in vc.mensagens_das_conversas([c["id"] for c in convs], desde=janela):
        if not m.get("deleted_at"):
            msgs[m["conversation_id"]].append(m)
    for k, ms in list(msgs.items()):
        ms.sort(key=lambda m: m["created_at"])
        if any((m.get("body") or "").startswith(AVISO_INTERNO) for m in ms):
            del msgs[k]

    card_do_cliente = {}
    for cid, c in cards.items():
        card_do_cliente.setdefault(c.get("client_id"), cid)

    # Follow-ups que a Luna ja tem agendados: o time nao deve repetir o mesmo toque.
    org = {"organization_id": "eq." + config.chat_organization_id}
    try:
        max_tent = ((revisao_luna.baixar_config(vc).get("proactive") or {}).get("maxAttempts"))
    except Exception:
        max_tent = None
    leads = vc._buscar_tabela("proactive_leads", {"select": "*", **org, "status": "eq.active"})
    luna = {l["conversation_id"]: followup_da_luna(l, max_tent) for l in leads}
    enviados = vc._buscar_tabela("proactive_lead_events", {"select": "id", **org, "kind": "eq.sent",
                                                           "occurred_at": "gte." + desde.isoformat()})
    contato_de = {c["id"]: c.get("contacts") or {} for c in convs}
    faltam = [l["contact_id"] for l in leads if l["conversation_id"] not in contato_de and l.get("contact_id")]
    extra = {x["id"]: x for x in vc._buscar_tabela("contacts", {
        "select": "id,name,custom_name,phone", "id": "in.(%s)" % ",".join(faltam)})} if faltam else {}
    agenda_luna = []
    for l in leads:
        ct = contato_de.get(l["conversation_id"]) or extra.get(l.get("contact_id")) or {}
        cid = card_do_cliente.get(fone_cliente.get(_fone(ct.get("phone"))))
        if cid:
            cards[cid]["followup_da_luna"] = luna[l["conversation_id"]]
        agenda_luna.append(dict(luna[l["conversation_id"]], contato=_primeiro(ct.get("custom_name") or ct.get("name")),
                                card=cid[:8] if cid else None))
    agenda_luna.sort(key=lambda x: x["proximo_contato"] or "")

    sem_card, esperando, conversas_pv = [], [], []
    for c in convs:
        ms = msgs.get(c["id"]) or []
        if not ms:
            continue
        contato = c.get("contacts") or {}
        nome = _primeiro(contato.get("custom_name") or contato.get("name"))
        pv_card = (pos_venda or {}).get(fone_cliente.get(_fone(contato.get("phone"))))
        tipos = tipos_pos_venda(_tags(c))
        reais_pv = [m for m in ms if _papel(m, nomes) not in ("NOTA", "AUTOMACAO")]
        ultima_pv = reais_pv[-1] if reais_pv else None
        esperando_h = _horas(_ts(ultima_pv["created_at"]), agora) if ultima_pv and ultima_pv.get("direction") == "in" else None
        esperando_h = esperando_h if esperando_h and esperando_h >= 0.5 else None
        # pos-venda = etiqueta PV, ou cliente com viagem perto no CRM esperando resposta. Vai so para o bloco do dono,
        # nunca para a fila dos atendentes. Cliente de viagem perto que so conversa (sem esperar) segue o fluxo normal.
        if tipos or (pv_card and esperando_h):
            conversas_pv.append({"contato": nome, "tipos": tipos or ["Sem etiqueta"], "card": (pv_card or {}).get("titulo"),
                                 "embarque_em_dias": (pv_card or {}).get("dias_para_embarque"),
                                 "horas_esperando": esperando_h,
                                 "conversa": ["%s %s: %s" % (_ts(m["created_at"]).astimezone(BRT).strftime("%d/%m %H:%M"), _papel(m, nomes),
                                              (m.get("body") or "[%s]" % (m.get("media_type") or "mídia"))[:160])
                                              for m in ms[-4:]]})
            continue
        texto = ["%s %s: %s" % (_ts(m["created_at"]).astimezone(BRT).strftime("%d/%m %H:%M"), _papel(m, nomes),
                                (m.get("body") or "[%s]" % (m.get("media_type") or "mídia"))[:280])
                 for m in ms[-MSGS_POR_CONVERSA:]]
        cid = card_do_cliente.get(fone_cliente.get(_fone(contato.get("phone"))))
        reais = [m for m in ms if _papel(m, nomes) not in ("NOTA", "AUTOMACAO")]  # automacao nao e resposta
        ultima = reais[-1] if reais else None
        h = _horas(_ts(ultima["created_at"]), agora) if ultima and ultima.get("direction") == "in" else None
        h = h if h is not None and h >= 0.5 else None
        quem = [_papel(m, nomes) for m in reais if _papel(m, nomes).startswith("EQUIPE") and _papel(m, nomes) != "EQUIPE(ex-membro)"]
        if cid:
            cards[cid]["conversa"] = texto
            if h:
                cards[cid]["esperando_h"] = h
        elif any(_papel(m, nomes) == "CLIENTE" for m in ms):
            ult = quem[-1][7:-1] if quem else None  # "EQUIPE(Ana)" -> "Ana"; so atendente vira dono
            sem_card.append({"id": "conv-" + c["id"][:8], "contato": nome, "etiquetas": _tags(c), "conversa": texto,
                             "horas_esperando": h, "dono": ult if ult in ATENDENTES else None,
                             "followup_da_luna": luna.get(c["id"])})
        if h:
            esperando.append({"contato": nome, "card": cid[:8] if cid else None, "horas_esperando": h,
                              "ultimo_do_time": quem[-1] if quem else None,
                              "luna_retoma_em": (luna.get(c["id"]) or {}).get("proximo_contato")})
    esperando.sort(key=lambda x: -x["horas_esperando"])
    historico_antigo(vc, agora, cards, fone_cliente, nomes)
    return sem_card, esperando, metricas_time(msgs, nomes), agenda_luna, len(enviados), conversas_pv


# --- autoavaliacao ---------------------------------------------------

def conferir_previsoes(linhas, situacao):
    """Ultima previsao de cada card na semana x o que o CRM diz hoje."""
    ultima = {}
    for l in sorted(linhas, key=lambda l: l["criado_em"]):
        for p in l.get("previsoes") or []:
            ultima[p["quote_id"]] = dict(p, previsto_em=l["criado_em"][:10])
    itens = [dict(p, hoje=situacao.get(q, "não achei no CRM")) for q, p in ultima.items()]
    placar = {}
    for faixa, cond in (("chance_70_ou_mais", lambda c: c >= 70), ("chance_abaixo_70", lambda c: c < 70)):
        g = [i for i in itens if cond(i["chance_pct"])]
        placar[faixa] = {"n": len(g), "fecharam": sum(i["hoje"] == "fechou" for i in g),
                         "perderam": sum(i["hoje"] == "perdeu" for i in g)}
    return {"placar": placar, "itens": itens}


# --- IA ---------------------------------------------------------------

SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["topo", "itens", "rodape", "aprendizados"],
    "properties": {
        "topo": {"type": "string"},
        "itens": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["id", "assunto", "acao", "motivo", "secao", "chance_pct", "prioridade"],
            "properties": {"id": {"type": "string"}, "assunto": {"type": "string"}, "acao": {"type": "string"},
                           "motivo": {"type": "string"}, "secao": {"type": "string", "enum": list(SECOES_IA)},
                           "chance_pct": {"type": ["integer", "null"]}, "prioridade": {"type": "integer"}}}},
        "rodape": {"type": "string"},
        "aprendizados": {"type": "string"},
    },
}


def pensar(dados, turno, semanal, aprendizados, agora):
    sistema = open(PLAYBOOK, encoding="utf-8").read()
    if aprendizados:
        sistema += "\n\n## Seus aprendizados das semanas anteriores\n" + aprendizados
    rodada = {"manha": "Briefing da manhã (08h)", "noite": "Resumo do fim do dia (20h30)"}[turno]
    pedido = (
        "Rodada: %s%s. Agora: %s (Brasília).\n"
        "Escreva `topo` e `rodape` no formato desta rodada e, em `itens`, exatamente um item para cada id de "
        "`itens_para_escrever` (o sistema monta os blocos por pessoa e as filas com eles). `aprendizados`: vazio, "
        "exceto na rodada semanal.\n\nDADOS:\n%s" % (
            rodada, " + rodada semanal" if semanal else "",
            agora.astimezone(BRT).strftime("%A %d/%m/%Y %H:%M"),
            json.dumps(dados, ensure_ascii=False, default=str)))
    corpo = json.dumps({
        "model": os.environ.get("OPENAI_MODEL_GESTOR") or os.environ.get("OPENAI_MODEL") or "gpt-6-luna",
        "messages": [{"role": "system", "content": sistema}, {"role": "user", "content": pedido}],
        "response_format": {"type": "json_schema",
                            "json_schema": {"name": "gestor", "strict": True, "schema": SCHEMA}},
    }).encode()
    req = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions", data=corpo,
        headers={"Authorization": "Bearer " + config.openai_key,
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=420) as r:  # modelo de raciocinio + ~65 mil chars: leva minutos
        return json.loads(json.loads(r.read().decode())["choices"][0]["message"]["content"])


CABECALHOS = ("⚡", "🛎️", "💬", "🚨", "📅", "🧳", "🤝", "1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "🌅", "🌤️", "➕", "⏳", "👥", "🤖", "👤", "📊", "⏱️", "🎯", "🌙", "👏", "💡", "🧭")


def arrumar_espacos(msg):
    """Formato fixo, sem depender da IA: uma linha em branco entre clientes e antes de cada
    titulo de secao (menos logo abaixo do titulo da pessoa), e sem ' · ' nem ponto solto no fim da linha; secoes numeradas 1, 2, 3 por pessoa."""
    saida, n = [], 0
    for linha in re.sub(r"[ \t]*[·.][ \t]*$", "", msg, flags=re.M).split("\n"):
        linha = linha.rstrip()
        if not linha:
            continue
        if linha.startswith(("👤", "👥")):
            n = 0
        elif re.match(r"[1-5]\ufe0f\u20e3", linha):  # numeracao 1, 2, 3 sempre seguida, mesmo sem secao no meio
            n += 1
            linha = "%d\ufe0f\u20e3%s" % (n, linha[3:])
        ant = saida[-1] if saida else ""
        if ant and ((linha.startswith("• ") and ant.startswith(("• ", "👉")))
                    or linha.startswith("👤")
                    or (linha.startswith(CABECALHOS) and not ant.startswith(("👤", "👥", "🌅", "🌤️")))):
            saida.append("")
        saida.append(linha)
    return "\n".join(saida)


def _nome(s):
    s = (s or "?").strip()
    return s[:1].upper() + s[1:]


def _limpo(t, teto):
    """Texto da IA (nao confiavel) numa linha so, sem negrito solto nem ponto final, com teto de tamanho."""
    t = re.sub(r"\s+", " ", str(t or "")).replace("*", "").strip().rstrip(".")
    return t if len(t) <= teto else t[:teto - 1].rstrip() + "…"


def _reais(v):
    """850 -> 'R$ 850'; 3600 -> 'R$ 3,6 mil'; 38000 -> 'R$ 38 mil'; vazio/zero -> ''."""
    v = float(v or 0)
    if v <= 0:
        return ""
    if v < 1000:
        return "R$ %d" % round(v)
    return ("R$ %.1f mil" % (v / 1000)).replace(".0 mil", " mil").replace(".", ",") if v < 10000 else "R$ %d mil" % round(v / 1000)


def itens_da_fila(cards, sem_card):
    """Todo card acionavel e toda conversa sem card viram 1 item com dono e secao decididos aqui, no codigo.
    Dono: quem vai puxar (sugestao) > responsavel do CRM > None ('Sem dono')."""
    itens = []
    for c in cards.values():
        if _acionavel(c):
            itens.append({"id": c["id"], "tipo": "card", "cliente": c["cliente"], "assunto": c.get("titulo"),
                          "valor": c.get("valor"), "secao": secao_do_card(c),
                          "dono": c.get("puxar_por") or c.get("responsavel"),
                          "puxar_de": c["responsavel"] if c.get("puxar_por") else None,
                          "cards": c.get("cards_do_cliente"), "dias": c.get("dias_na_coluna") or 0,
                          "motivo": "%s há %d dia%s" % (c["coluna"], c["dias_na_coluna"], "" if c["dias_na_coluna"] == 1 else "s")
                          if c.get("dias_na_coluna") is not None else c["coluna"]})
    for s in sem_card:
        itens.append({"id": s["id"], "tipo": "conversa", "cliente": s["contato"], "assunto": "sem card no CRM",
                      "valor": None, "secao": "novas", "dono": s.get("dono"), "puxar_de": None, "cards": None, "dias": 0,
                      "motivo": "esperando há %dh" % s["horas_esperando"] if s.get("horas_esperando") else "conversa sem card"})
    return itens


def aplicar_ia(itens, ia):
    """A IA escreve assunto/acao/motivo/chance/prioridade e pode: subir card para 'fechar', mandar para 'demais'
    (so atualizar o CRM) ou 'aguardar' (cliente pediu data). So conversa sem card pode ser ignorada (nao e lead).
    Item que a IA esqueceu sai com texto padrao: nenhum cliente some da mensagem."""
    por_id = {x.get("id"): x for x in ia or []}
    saida = []
    for it in itens:
        r = por_id.get(it["id"]) or {}
        s = r.get("secao") if r.get("secao") in SECOES_IA else it["secao"]
        if it["tipo"] == "card":
            s = "demais" if s == "ignorar" else s if s in ("fechar", "demais", "aguardar") else it["secao"]
            if it["puxar_de"]:
                s = "puxar"
        if s == "ignorar":
            continue
        ch = r.get("chance_pct")
        saida.append(dict(it, secao=s, assunto=_limpo(r.get("assunto"), 40) or _limpo(it["assunto"], 40),
                          acao=_limpo(r.get("acao"), 90) or ("ler a conversa e responder" if it["tipo"] == "conversa"
                                                             else "abrir a conversa e definir o próximo passo"),
                          motivo=_limpo(r.get("motivo"), 70) or it["motivo"],
                          chance=max(0, min(100, int(ch))) if isinstance(ch, (int, float)) and ch > 0 else None,
                          prioridade=r["prioridade"] if isinstance(r.get("prioridade"), int) else -1))
    return saida


def _item(it):
    """2 linhas: quem/o que/quanto e, embaixo, o que fazer (e por que)."""
    topo = " · ".join(x for x in ("*%s*" % _nome(it["cliente"]), it.get("assunto"), _reais(it.get("valor")),
                                  "🔥 %d%%" % it["chance"] if it.get("chance") else "",
                                  "%d cards" % it["cards"] if (it.get("cards") or 0) > 1 else "") if x)
    acao = _nome(it["acao"])
    return ["• " + topo, "👉 %s (%s)" % (acao, it["motivo"]) if it.get("motivo") else "👉 " + acao]


def _secao(titulo, lista):
    """Ate POR_SECAO clientes com acao; os demais desta secao na linha 'Na fila', na ordem de atendimento."""
    lista = sorted(lista, key=lambda x: (-x["prioridade"], -(x["dias"] or 0)))
    linhas = [titulo]
    for it in lista[:POR_SECAO]:
        linhas += _item(it)
    if len(lista) > POR_SECAO:
        linhas.append("➕ *Na fila (%d)*: %s" % (len(lista) - POR_SECAO, ", ".join(_nome(x["cliente"]) for x in lista[POR_SECAO:])))
    return linhas


def bloco_pessoa(cabecalho, itens):
    por = defaultdict(list)
    for it in itens:
        por[it["secao"]].append(it)
    linhas, n = [cabecalho], 0
    for fase, secoes in (("🌅 *Comece por aqui*", SECOES[:2]), ("🌤️ *Depois*", SECOES[2:])):
        presentes = [(s, t) for s, t in secoes if por[s]]
        if presentes:
            linhas.append(fase)
        for s, t in presentes:
            n += 1
            linhas += _secao("%d️⃣ %s" % (n, t), por[s])
    for de in sorted({it["puxar_de"] for it in por["puxar"]}):
        linhas += _secao("🤝 *Puxar do %s (se tiver folga)*" % de, [it for it in por["puxar"] if it["puxar_de"] == de])
    if por["aguardar"]:
        linhas.append("⏳ *Não abordar antes da data combinada*: " + ", ".join(
            "%s (%s)" % (_nome(it["cliente"]), it["motivo"]) for it in por["aguardar"]))
    return linhas


def montar_blocos(itens, atendentes, em_jogo):
    """Um bloco por atendente (quem tem mais, primeiro) e o 'Sem dono'. Cada cliente aparece uma vez."""
    por_dono = defaultdict(list)
    for it in itens:
        por_dono[it["dono"]].append(it)
    pessoas = [a for a in atendentes if a.lower() not in EX_EQUIPE]
    pessoas += [p for p in por_dono if p and p not in pessoas]
    pessoas.sort(key=lambda p: -len(por_dono[p]))
    linhas = []
    for p in pessoas:
        qtd = sum(it["secao"] != "aguardar" for it in por_dono[p])
        if not qtd and not por_dono[p]:
            linhas.append("👤 *%s* · tudo em dia ✅" % p)
            continue
        cab = " · ".join(x for x in ("👤 *%s*" % p, "%d cliente%s" % (qtd, "" if qtd == 1 else "s"),
                                     "%s em jogo" % _reais(em_jogo.get(p)) if _reais(em_jogo.get(p)) else "") if x)
        linhas += bloco_pessoa(cab, por_dono[p])
    if por_dono[None]:
        linhas += bloco_pessoa("👥 *Sem dono* · quem tiver folga assume e troca o responsável no CRM", por_dono[None])
    return "\n".join(linhas)


ESPERA_NOVA_H, ESPERA_H, TETO_H, ITENS_POR_PESSOA = 2, 3, 48, 6
PV_ITENS, PV_ESPERA_MEIO_H = 6, 2


def _quando(dias):
    """dias ate o embarque -> 'em 5h' / 'amanhã' / 'em 3 dias'."""
    return "em %dh" % max(1, round(dias * 24)) if dias < 1 else "amanhã" if dias < 2 else "em %d dias" % int(dias)


def bloco_pos_venda(cards, conversas, turno="manha"):
    """Bloco do pos-venda do dono do negocio, 100% em codigo. Entra: pedidos de cliente em conversa (por tipo,
    quem espera ha mais tempo primeiro). Embarque/check-in/viajando ficam de fora: o dono acompanha no CRM.
    `cards` fica na assinatura so p/ nao mexer nos chamadores. Vazio = ''."""
    pedidos = sorted(conversas, key=lambda c: (c.get("horas_esperando") is None, -(c.get("horas_esperando") or 0)))
    linhas = []
    if pedidos:
        linhas.append("💬 *Clientes pedindo*")
        for c in pedidos[:PV_ITENS]:
            tipos = " + ".join(c["tipos"])
            acao = "ver o pedido, responder e pôr a etiqueta PV do tipo" if c["tipos"] == ["Sem etiqueta"] \
                else PV_ACAO[next(t for t in c["tipos"] if t in PV_ACAO)]
            esp = " · esperando há %dh" % round(c["horas_esperando"]) if c.get("horas_esperando") else ""
            emb = " · embarca %s" % _quando(c["embarque_em_dias"]) if c.get("embarque_em_dias") is not None \
                and c["embarque_em_dias"] <= 7 else ""
            linhas += ["• *%s* · %s · %s%s%s" % (c["contato"], c.get("card") or "sem card no pós-venda", tipos, esp, emb),
                       "👉 " + _nome(acao)]
        if len(pedidos) > PV_ITENS:
            linhas.append("➕ *Na fila (%d)*: %s" % (len(pedidos) - PV_ITENS, ", ".join(c["contato"] for c in pedidos[PV_ITENS:])))
    if not linhas:
        return ""
    return arrumar_espacos("\n".join(["🛎️ *Pós-venda*" + (" · %s" % POS_VENDA_DONO if POS_VENDA_DONO else "")] + linhas))


def inserir_bloco(msg, bloco):
    """Poe o bloco antes de 'Sem dono' (ou de 🤖 / 💡, ou no fim), com linha em branco dos dois lados."""
    if not bloco:
        return msg
    linhas = msg.split("\n")
    pos = next((i for i, l in enumerate(linhas) if l.startswith(("👥", "🤖", "💡"))), len(linhas))
    return "\n".join(linhas[:pos] + [bloco, ""] + linhas[pos:]).strip("\n") if pos < len(linhas) \
        else msg.rstrip("\n") + "\n\n" + bloco


def checagem_meio(cards, esperando, conversas_pv=()):
    """Checagem do meio-dia, sem IA: cotacao nova sem atendimento ha mais de 2h e cliente esperando resposta
    ha mais de 3h, por atendente, do mais antigo para o mais novo. Nada esperando = None (nao manda nada).
    Dono: responsavel do card; sem card, quem falou por ultimo se for atendente; senao 'Sem dono'."""
    por_id = {c["id"]: c for c in cards.values()}
    itens, vistos = defaultdict(list), set()

    def dono(card, quem):
        nome = (card or {}).get("responsavel")
        if not nome and (quem or "").startswith("EQUIPE("):
            nome = quem[7:-1]
        # so atendente recebe a tarefa (o dono do negocio e ex-equipe ficam de fora); o resto vai para "Sem dono"
        return nome if nome and nome not in ("celular", "ex-membro") and (not ATENDENTES or nome in ATENDENTES) else None

    for e in esperando:
        if not ESPERA_H <= e["horas_esperando"] <= TETO_H:  # acima do teto ja e caso de follow-up, vai no briefing
            continue
        card = por_id.get(e.get("card"))
        if card:
            vistos.add(card["id"])
        itens[dono(card, e.get("ultimo_do_time"))].append((
            e["horas_esperando"], _primeiro(e.get("contato")),
            (card or {}).get("titulo") or "sem card no CRM", "cliente esperando"))
    for c in cards.values():
        h = c.get("horas_na_coluna")
        if c["coluna"] == "Aguardando Atendimento" and c["id"] not in vistos and h is not None \
                and ESPERA_NOVA_H <= h <= TETO_H:
            itens[c.get("responsavel")].append((h, c["cliente"], c.get("titulo") or "cotação nova", "cotação nova parada"))
    pv = [c for c in conversas_pv if (c.get("horas_esperando") or 0) >= PV_ESPERA_MEIO_H]
    if not itens and not pv:
        return None

    def bloco(pessoa, lista):
        lista = sorted(lista, key=lambda x: -x[0])
        unicos, nomes = [], set()  # o mesmo cliente com 2 cards/conversas aparece 1 vez (a espera mais longa)
        for it in lista:
            if it[1].lower() not in nomes:
                nomes.add(it[1].lower())
                unicos.append(it)
        acao = "Assumir e responder" if pessoa is None else "Responder agora"
        linhas = []
        for h, n, a, t in unicos[:ITENS_POR_PESSOA]:
            linhas += ["• *%s* · %s" % (n, a), "👉 %s (%s há %dh)" % (acao, t, h)]
        if len(unicos) > ITENS_POR_PESSOA:
            linhas.append("➕ *Na fila (%d)*: %s" % (len(unicos) - ITENS_POR_PESSOA,
                                                    ", ".join(x[1] for x in unicos[ITENS_POR_PESSOA:])))
        return ["👤 *%s*" % pessoa if pessoa else "👥 *Sem dono* · quem tiver folga assume"] + linhas

    texto = ["⚡ *Checagem das 13h30* · responda agora, do mais antigo para o mais novo: cliente esperando é venda esfriando"]
    for pessoa, lista in sorted(itens.items(), key=lambda kv: (kv[0] is None, -len(kv[1]))):
        texto += bloco(pessoa, lista)
    return inserir_bloco(arrumar_espacos("\n".join(texto)), bloco_pos_venda([], pv))


def linha_equilibrio(msg, sugestoes):
    """Aviso da sugestao de equilibrio, escrito pelo codigo (a IA esquecia): vai antes de 'Sem dono'/'Luna' ou no fim."""
    quem = "; ".join("%s está com mais cards: %s, puxe %d para você" % (r["de"], r["para"], r["qtd"]) for r in sugestoes)
    linha = '🤝 *Sugestão para equilibrar a fila*: %s (os cards estão no bloco "Puxar" de quem vai receber). Quem puxar troca o responsável no CRM; o agente não muda nada lá' % quem
    linhas = msg.split("\n")
    pos = next((i for i, l in enumerate(linhas) if l.startswith(("👥", "🤖"))), len(linhas))
    return arrumar_espacos("\n".join(linhas[:pos] + [linha] + linhas[pos:]))


def validar(saida):
    """Saida da IA e dado nao confiavel: topo obrigatorio, topo/rodape com teto. Os itens so valem para ids
    que o codigo montou (aplicar_ia) e as previsoes saem deles (previsoes_dos_itens)."""
    topo = (saida.get("topo") or "").strip()
    if not topo:
        raise ValueError("IA devolveu topo vazio")
    return topo[:1500], (saida.get("rodape") or "").strip()[:2500], saida.get("itens") or [], \
        (saida.get("aprendizados") or "").strip()


def previsoes_dos_itens(itens):
    return [{"quote_id": it["id"], "cliente": it["cliente"], "chance_pct": it["chance"], "motivo": it["motivo"]}
            for it in itens if it["tipo"] == "card" and it.get("chance")]


def partes(texto, limite=3400):
    """O Telegram corta em 4096 (com o HTML do negrito): divide entre blocos (pessoa, Sem dono, pos-venda...)
    e, se um bloco sozinho passar do limite, entre clientes. Nada e cortado."""
    pedacos = []
    for b in re.split(r"\n\n(?=👤|👥|🛎️|🤝 \*Sugest|🤖|💡|🎯|🧭)", texto):
        pedacos += [b] if len(b) <= limite else b.split("\n\n")
    out = [""]
    for p in pedacos:
        if out[-1] and len(out[-1]) + 2 + len(p) > limite:
            out.append("")
        out[-1] = out[-1] + "\n\n" + p if out[-1] else p
    return [x for x in out if x]


# --- entrega e historico ---------------------------------------------

class EntregaFalhouError(Exception):
    pass


def entregar(texto, so_whatsapp=False):
    """WhatsApp do time pelo OpenWA quando configurado; senao (ou se falhar) Telegram.
    so_whatsapp: copia de teste - nunca cai no Telegram (a nuvem ja manda la; cairia em duplicidade)."""
    url, sessao, chave, grupo = (os.environ.get(k, "") for k in (
        "OPENWA_URL", "OPENWA_SESSION_ID", "OPENWA_API_KEY", "WHATSAPP_GRUPO_TIME"))
    aviso = ""
    if url and sessao and chave and grupo:
        req = urllib.request.Request(
            "%s/api/sessions/%s/messages/send-text" % (url.rstrip("/"), sessao),
            data=json.dumps({"chatId": grupo, "text": texto}).encode(),
            headers={"content-type": "application/json", "x-api-key": chave})
        try:
            urllib.request.urlopen(req, timeout=30).read()
            return "whatsapp", None
        except Exception as e:
            aviso = "⚠️ WhatsApp falhou (%s), enviado aqui.\n\n" % str(e)[:120]
            if so_whatsapp:
                return None, str(e)[:200]
    if so_whatsapp:
        return None, "OpenWA nao configurado (OPENWA_URL/SESSION_ID/API_KEY/WHATSAPP_GRUPO_TIME)"
    for parte in partes(aviso + texto):
        tg = re.sub(r"\*([^*\n]+)\*", r"<b>\1</b>", html.escape(parte))
        ok, erro = alertas.enviar_telegram(config.telegram_token, config.telegram_chat, tg)
        if not ok:
            return None, erro
    return "telegram", None


def historico():
    try:
        return supabase_rest.select(config.supabase_web_url, config.supabase_web_service_key, TABELA,
                                    {"select": "criado_em,turno,semanal,previsoes,aprendizados",
                                     "order": "criado_em.desc", "limit": "40"})
    except Exception as e:
        print("aviso: sem historico (%s) - segue como primeira rodada" % str(e)[:120])
        return []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--turno", choices=("manha", "meio", "noite"), help="padrao: pela hora de Brasilia; meio = checagem das 13h30 sem IA")
    ap.add_argument("--semanal", action="store_true", help="forca a autoavaliacao (padrao: sabado a noite)")
    ap.add_argument("--plano", action="store_true", help="chama a IA e imprime, sem enviar nem gravar")
    ap.add_argument("--dados", action="store_true", help="so imprime o JSON coletado, sem IA")
    ap.add_argument("--copia-whatsapp", action="store_true",
                    help="teste: gera como o normal e manda SO pelo OpenWA; nao grava historico nem cai no Telegram")
    a = ap.parse_args()

    agora = dt.datetime.now(dt.timezone.utc)
    local = agora.astimezone(BRT)
    turno = a.turno or ("manha" if local.hour < 13 else "meio" if local.hour < 17 else "noite")
    semanal = a.semanal or (turno == "noite" and local.weekday() == 5)

    hist = historico()
    ultima = _ts(hist[0]["criado_em"]) if hist else None
    desde = max(ultima, agora - dt.timedelta(hours=72)) if ultima else agora - dt.timedelta(hours=24)
    aprendizados = next((h["aprendizados"] for h in hist if h.get("aprendizados")), "")

    cards, mov, fone_cliente, situacao, pos_venda = coletar_crm(agora, desde)
    unir_por_cliente(cards)
    sugestoes_puxar = equilibrar(cards, ATENDENTES)
    try:
        sem_card, esperando, time, agenda_luna, luna_enviados, conversas_pv = coletar_chat(
            agora, desde, cards, fone_cliente, pos_venda)
    except (ErroVollyChat, OSError) as e:  # OSError: timeout/conexao derrubada
        print("aviso: VollyChat indisponivel (%s) - segue so com o CRM" % str(e)[:120])
        sem_card, esperando, time = [], [], {"aviso": "VollyChat indisponível nesta rodada"}
        agenda_luna, luna_enviados, conversas_pv = None, None, []
    mov["followups_enviados_pela_luna"] = luna_enviados

    dados = {"movimento_desde": desde.astimezone(BRT).strftime("%d/%m %H:%M"), "movimento": mov,
             "esperando_resposta": esperando,
             "cards": [{k: v for k, v in c.items() if k != "client_id"} for c in cards.values()],
             "conversas_sem_card": sem_card, "followups_agendados_da_luna": agenda_luna, "time": time}
    if semanal:
        semana = [h for h in hist if _ts(h["criado_em"]) >= agora - dt.timedelta(days=7)]
        dados["previsoes_anteriores"] = conferir_previsoes(semana, situacao)
    itens = itens_da_fila(cards, sem_card)
    dados["itens_para_escrever"] = [it["id"] for it in itens]
    dados["atendentes"] = ATENDENTES
    dados["sugestao_de_puxar"] = sugestoes_puxar
    em_jogo = defaultdict(float)  # a soma sai do codigo: a IA somando de cabeca erra e varia entre rodadas
    for c in cards.values():
        if c["funil"] == "Funil Comercial" and c.get("responsavel") and c.get("valor"):
            em_jogo[c["responsavel"]] += float(c["valor"])
    dados["em_jogo_por_pessoa"] = {k: round(v) for k, v in em_jogo.items()}
    numeros = {"pos_venda_cards": len(pos_venda), "pos_venda_conversas": len(conversas_pv), "cards_abertos": len(cards), "esperando": len(esperando), "sem_card": len(sem_card),
               "aprovados": len(mov["aprovados"]), "perdidos": len(mov["perdidos"]),
               "cards_novos": len(mov["cards_novos"]), "emissoes": len(mov["emissoes"]),
               "luna_agendados": len(agenda_luna or []), "luna_enviados": luna_enviados}
    print("turno=%s semanal=%s desde=%s %s" % (turno, semanal, desde.isoformat()[:16], numeros))

    if a.dados:
        if not NO_ACTIONS:
            print(json.dumps(dados, ensure_ascii=False, indent=1, default=str))
        return

    if turno == "meio":  # sem IA e sem historico: nao gasta OpenAI nem desloca a janela das outras rodadas
        mensagem = checagem_meio(cards, esperando, conversas_pv)
        if not mensagem:
            print("checagem: ninguem esperando alem do limite, nada enviado")
            return
        if not NO_ACTIONS:
            print("\n" + mensagem)
        if a.plano:
            print("--plano: nada enviado.")
            return
        canal, erro = entregar(mensagem, so_whatsapp=a.copia_whatsapp)
        print("entrega:", canal or "FALHOU (%s)" % erro)
        if not canal:
            raise EntregaFalhouError(erro)
        return

    topo, rodape, itens_ia, novos_aprendizados = validar(pensar(dados, turno, semanal, aprendizados, agora))
    itens = aplicar_ia(itens, itens_ia)
    previsoes = previsoes_dos_itens(itens)
    mensagem = arrumar_espacos("\n".join([topo, montar_blocos(itens, ATENDENTES, dados["em_jogo_por_pessoa"]), rodape]))
    if turno == "manha" and sugestoes_puxar:
        mensagem = linha_equilibrio(mensagem, sugestoes_puxar)
    mensagem = inserir_bloco(mensagem, bloco_pos_venda(list(pos_venda.values()), conversas_pv, turno))
    if not NO_ACTIONS:  # repo do Actions e publico: mensagem tem nome de cliente
        print("\n" + mensagem + "\n\nprevisoes: " + json.dumps(previsoes, ensure_ascii=False))
        if novos_aprendizados:
            print("\naprendizados:\n" + novos_aprendizados)
    if a.plano:
        print("--plano: nada enviado, nada gravado.")
        return

    if a.copia_whatsapp:
        canal, erro = entregar(mensagem, so_whatsapp=True)
        print("copia-whatsapp:", canal or "FALHOU (%s)" % erro, "- nada gravado")
        if not canal:
            raise EntregaFalhouError(erro)
        return
    canal, erro = entregar(mensagem)
    print("entrega:", canal or "FALHOU (%s)" % erro)
    try:
        supabase_rest.inserir(config.supabase_web_url, config.supabase_web_service_key, TABELA, {
            "turno": turno, "semanal": semanal, "mensagem": mensagem, "previsoes": previsoes,
            "aprendizados": novos_aprendizados if semanal and novos_aprendizados else None,
            "canal": canal, "numeros": numeros})
    except Exception as e:
        print("aviso: nao gravou o historico (%s)" % str(e)[:200])
    if not canal:  # excecao com nome: o log publico (LOG_SEGURO) mostra o tipo, sys.exit sairia mudo
        raise EntregaFalhouError(erro)


if __name__ == "__main__":
    main()
