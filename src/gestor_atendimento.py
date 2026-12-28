"""Gestor de atendimento: briefing das 08h, checagem das 13h30 (sem IA) e resumo das 21h (seg-sab) pro time.

Le o CRM da Volly (src/volly.py) e o VollyChat (src/volly_chat.py), monta uma
ficha por lead aberto (coluna, dias parado, follow-up, conversa recente),
manda pra OpenAI junto com o playbook (docs/atendimento/gestor/playbook.md) e
entrega a mensagem pronta no grupo do time no WhatsApp (OpenWA) - ou no
Telegram, enquanto o OpenWA nao esta no ar.

Cada rodada fica em `gestor_atendimento` (Supabase do painel). No sabado as
21h a rodada e "semanal": as previsoes de lead quente da semana sao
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
import random
import re
import sys
import time
import unicodedata
import urllib.error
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
MSGS_POR_CONVERSA = 8    # ultimas mensagens de cada conversa que vao pra IA (mais = mais tokens, pouco ganho)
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
COLUNAS_MOVEIS = ("Follow-up · Sem resposta", "Follow-up · Reativação", "Monitoramento", "Não fechou")
# Fechado = pago e bilhete enviado; falta so o dono lancar os dados financeiros e mover para Aprovado.
COLUNA_FECHADO = "Fechado"
# Colunas criadas depois (sem column_key fixo) em que o card esta encerrado e nao vira tarefa.
COLUNAS_ENCERRADAS = ("Não voltou", COLUNA_FECHADO)
# Etapas do Funil Comercial que a IA pode indicar como a certa para o card, lendo a conversa (revisao das 21h).
# O VollyChat fica de fora: as etiquetas e o funil de la sao da Luna; quem segue o cliente e o card do CRM.
ETAPAS_CRM = ("Aguardando Atendimento", "Em Cotação", "Monitoramento", "Proposta Enviada", "Negociação",
              "Follow-up · Sem resposta", "Follow-up · Reativação", "Emissão", COLUNA_FECHADO, "Perdido")
# Pos-venda (remarcacao, check-in, assento, reembolso...) e do dono do negocio (GESTOR_POS_VENDA, primeiro nome):
# o bloco 🛎️ e gerado aqui, em codigo, e nunca vira tarefa de atendente. O sinal vem das etiquetas do VollyChat.
POS_VENDA_DONO = (config.gestor_pos_venda or "").strip()
# "Ana=5584999990000,Carla=..." (fora do codigo, como os apelidos): marca a pessoa no grupo do WhatsApp
FONES = {k.strip(): re.sub(r"\D", "", v) for k, v in (x.split("=", 1) for x in (config.gestor_whatsapp or "").split(",") if "=" in x)}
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
        # fracao de segundo com 1-5 digitos ("...:12.345+00:00"): o fromisoformat do Python < 3.11 so aceita 3 ou 6
        d = dt.datetime.fromisoformat(re.sub(r"\.(\d{1,6})", lambda m: "." + m.group(1).ljust(6, "0"),
                                             str(s).replace("Z", "+00:00"), 1))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


def _fone(s):
    """Ultimos 8 digitos: casa com e sem o 9 e com/sem DDI."""
    d = re.sub(r"\D", "", s or "")
    return d[-8:] if len(d) >= 8 else ""


def _primeiro(nome):
    return (nome or "").strip().split(" ")[0] or "?"


def _chave(nome):
    """CRM grava "yasmim ..." e a lista tem "Yasmin": compara sem caixa, sem acento e com m/n final iguais."""
    s = unicodedata.normalize("NFKD", (nome or "").strip().lower()).encode("ascii", "ignore").decode()
    return re.sub(r"m$", "n", s)


def _responsavel(nome):
    """Primeiro nome de quem pode ficar com o card, grafado como em GESTOR_ATENDENTES; ex-equipe e quem nao
    atende (o dono) viram None = "Sem dono"."""
    p = _primeiro(nome) if nome else None
    if not p or _chave(p) in {_chave(x) for x in EX_EQUIPE}:
        return None
    return next((a for a in ATENDENTES if _chave(a) == _chave(p)), None) if ATENDENTES else p


def _nomes_membros(vc):
    return {m["user_id"]: _primeiro(m.get("display_name")) if m.get("display_name")
            else APELIDOS.get(m["user_id"][:8], "membro " + m["user_id"][:4]) for m in vc.memberships()}


def _completo(nome):
    """Nome do cliente como esta no card do CRM ou no contato da Volly (sem espaco sobrando): com varias Anas,
    so o primeiro nome nao diz qual e."""
    return " ".join((nome or "").split()) or "?"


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

def situacao_dos_cards(placements, funis, fechados=()):
    """id curto da cotacao -> 'fechou' | 'perdeu' | 'aberto (<coluna>)'.
    Uma cotacao pode estar no Comercial (perdido) e na Recuperacao ao mesmo
    tempo: ganho/recuperado em qualquer funil vale venda. `fechados`: column_keys da coluna Fechado."""
    cols = defaultdict(set)
    for p in placements:
        if funis.get(p.get("funnel_id")) in FUNIS_VENDA:
            cols[p["quote_id"][:8]].add(p["column_key"])
    out = {}
    for q, cs in cols.items():
        if cs & {"ganho", "recuperado", *fechados}:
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
    return c["coluna"] != "Não fechou" or (c.get("followup") or "").startswith(("atrasado", "hoje"))


# Ordem de trabalho: fechar > negociacao/proposta enviada > cotacao nova > follow-up frio > monitoramento.
# "followups" = so o follow-up frio (a Luna ja toca a maior parte): o que tem preco na mesa vai para "negociacao".
SECOES = ("fechar", "negociacao", "novas", "followups", "monitoramento", "demais")
SECOES_IA = SECOES + ("aguardar", "ignorar")
PROPOSTA_FRIA_DIAS = 5  # playbook: Proposta Enviada ha mais de 5 dias sem resposta vira follow-up pessoal


def secao_do_card(c):
    """Secao pela coluna do CRM (o codigo decide; a IA so pode subir para 'fechar' ou mandar para 'demais'/'aguardar')."""
    if c["coluna"] == "Emissão":
        return "fechar"
    nova = c["coluna"] in ("Aguardando Atendimento", "Em Cotação")
    if c["coluna"] in ("Negociação", "Proposta Enviada") and (
            c.get("esperando_h") or c["coluna"] == "Negociação" or (c.get("dias_na_coluna") or 0) <= PROPOSTA_FRIA_DIAS):
        return "negociacao"
    if c.get("esperando_h") and not nova:
        return "negociacao"  # cliente respondeu e ninguem retornou: vale como negociacao, em qualquer etapa
    if nova:
        return "novas"
    return "monitoramento" if c["coluna"] == "Monitoramento" else "followups"


def unir_por_cliente(cards):
    """Mesmo cliente com 2+ cards abertos aparece 1 vez: fica o acionavel da secao mais urgente; os outros saem do dict."""
    rank = {s: i for i, s in enumerate(SECOES)}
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

    cadastro = {c["id"]: c.get("name") for c in clientes}  # card as vezes so tem "Beatriz"; o cadastro, o nome todo

    def nome_cliente(q):
        return max((_completo(q.get("client_name")), _completo(cadastro.get(q.get("client_id")))),
                   key=lambda n: (n != "?", len(n)))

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
                    "id": q["id"][:8], "cliente": nome_cliente(q), "titulo": q.get("title"),
                    "etapa": etapa, "embarque": prox.strftime("%d/%m %H:%M") if prox else None,
                    "dias_para_embarque": round(dias, 1) if dias is not None else None, "viajando": viajando,
                    "companhia": cia, "localizador": loc}
        if funil not in FUNIS_VENDA or not q:
            continue
        col = p["column_key"]
        entrou = _ts(p.get("stage_entered_at")) or _ts(p.get("created_at"))
        resumo = {"id": q["id"][:8], "cliente": nome_cliente(q),
                  "titulo": q.get("title"), "valor": q.get("total_value"),
                  "responsavel": _responsavel(q.get("responsible_name"))}
        if entrou and entrou >= desde and col == "ganho":
            mov["aprovados"].append(resumo)
        if entrou and entrou >= desde and col == "perdido":
            mov["perdidos"].append(dict(resumo, motivo=motivos.get(q.get("lost_reason_id")),
                                        obs=(q.get("lost_reason_note") or None)))
        criado = _ts(p.get("created_at"))
        if funil == "Funil Comercial" and criado and criado >= desde:
            mov["cards_novos"].append(resumo)
        if col in FINAIS or titulos.get((p["funnel_id"], col)) in COLUNAS_ENCERRADAS or (
                col == "perdido_recente" and (not entrou or (agora - entrou).days > 15)):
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
    return cards, mov, fone_cliente, situacao_dos_cards(
        placements, funis, [k for (_, k), t in titulos.items() if t == COLUNA_FECHADO]), pos_venda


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


def dispensa_espera(ultima_in, encerrada_em, lead, agora):
    """Por que a ultima mensagem do cliente NAO pede resposta (ou None): 'encerrada' = o atendimento foi encerrado
    depois dela (se o cliente escrever de novo, volta a contar); 'luna' = retorno combinado, a Luna tem contato
    agendado a pedido do cliente ou de um atendente (se ela mesma decidiu, a pergunta segue aberta)."""
    if encerrada_em and encerrada_em >= ultima_in:
        return "encerrada"
    prox = _ts((lead or {}).get("next_contact_at"))
    if prox and prox > agora and followup_da_luna(lead, None)["quem_agendou"] != "Luna decidiu":
        return "luna"
    return None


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
    nomes = _nomes_membros(vc)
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
        agenda_luna.append(dict(luna[l["conversation_id"]], contato=_completo(ct.get("custom_name") or ct.get("name")),
                                card=cid[:8] if cid else None))
    agenda_luna.sort(key=lambda x: x["proximo_contato"] or "")
    lead_de = {l["conversation_id"]: l for l in leads}
    encerrado = {}  # conversa -> quando o atendimento foi encerrado ("Encerrar atendimento" fecha o protocolo)
    try:  # falha aqui so volta ao comportamento antigo
        for pr in vc.protocolos(inicio=(agora - dt.timedelta(days=30)).isoformat()):
            f = _ts(pr.get("closed_at"))
            if f and (pr.get("status") or "").lower() == "closed":
                encerrado[pr["conversation_id"]] = max(f, encerrado.get(pr["conversation_id"], f))
    except Exception as e:
        print("aviso: protocolos nao lidos (%s)" % str(e)[:120])
    dispensadas = defaultdict(int)

    sem_card, esperando, conversas_pv = [], [], []
    for c in convs:
        ms = msgs.get(c["id"]) or []
        if not ms:
            continue
        contato = c.get("contacts") or {}
        nome = _completo(contato.get("custom_name") or contato.get("name"))
        pv_card = (pos_venda or {}).get(fone_cliente.get(_fone(contato.get("phone"))))
        tipos = tipos_pos_venda(_tags(c))
        reais_pv = [m for m in ms if _papel(m, nomes) not in ("NOTA", "AUTOMACAO")]
        ultima_pv = reais_pv[-1] if reais_pv else None
        esperando_h = _horas(_ts(ultima_pv["created_at"]), agora) if ultima_pv and ultima_pv.get("direction") == "in" else None
        esperando_h = esperando_h if esperando_h and esperando_h >= 0.5 else None
        why = esperando_h and dispensa_espera(_ts(ultima_pv["created_at"]), encerrado.get(c["id"]), lead_de.get(c["id"]), agora)
        if why:
            dispensadas[why] += 1
            esperando_h = None
        # Candidata a pos-venda = etiqueta PV, ou cliente com viagem perto esperando resposta. E so DICA: a conversa segue
        # tambem o fluxo de venda e a IA decide pelo tom do que foi dito (etiqueta nem sempre esta atualizada; o cliente
        # pode pedir reembolso e cotacao de hotel na mesma conversa). Sem IA (13h/17h) a candidata vai direto ao bloco do dono.
        pv_info = None
        if tipos or (pv_card and esperando_h):
            pv_info = {"contato": nome, "tipos": tipos or ["Sem etiqueta"], "card": (pv_card or {}).get("titulo"),
                       "embarque_em_dias": (pv_card or {}).get("dias_para_embarque"), "horas_esperando": esperando_h}
            conversas_pv.append(pv_info)
        texto = ["%s %s: %s" % (_ts(m["created_at"]).astimezone(BRT).strftime("%d/%m %H:%M"), _papel(m, nomes),
                                (m.get("body") or "[%s]" % (m.get("media_type") or "mídia"))[:280])
                 for m in ms[-MSGS_POR_CONVERSA:]]
        cid = card_do_cliente.get(fone_cliente.get(_fone(contato.get("phone"))))
        reais = [m for m in ms if _papel(m, nomes) not in ("NOTA", "AUTOMACAO")]  # automacao nao e resposta
        ultima = reais[-1] if reais else None
        h = _horas(_ts(ultima["created_at"]), agora) if ultima and ultima.get("direction") == "in" else None
        h = h if h is not None and h >= 0.5 else None
        why = h and dispensa_espera(_ts(ultima["created_at"]), encerrado.get(c["id"]), lead_de.get(c["id"]), agora)
        if why:
            dispensadas[why] += 1
            h = None
        quem = [_papel(m, nomes) for m in reais if _papel(m, nomes).startswith("EQUIPE") and _papel(m, nomes) != "EQUIPE(ex-membro)"]
        if cid:
            cards[cid]["conversa"] = texto
            if pv_info:
                cards[cid]["pos_venda_dica"] = pv_info
            if len(nome) > len(cards[cid]["cliente"]):  # card com so "Ana" e contato "Ana Paula Souza": fica o mais completo
                cards[cid]["cliente"] = nome
            if h:
                cards[cid]["esperando_h"] = h
        elif any(_papel(m, nomes) == "CLIENTE" for m in ms) and not (
                encerrado.get(c["id"]) and encerrado[c["id"]] >= _ts(ms[-1]["created_at"])):
            ult = quem[-1][7:-1] if quem else None  # "EQUIPE(Ana)" -> "Ana"; so atendente vira dono
            sem_card.append({"id": "conv-" + c["id"][:8], "contato": nome, "etiquetas": _tags(c), "conversa": texto,
                             "horas_esperando": h, "dono": _responsavel(ult) if ATENDENTES else None,
                             "followup_da_luna": luna.get(c["id"]), "pos_venda_dica": pv_info})
        if h:
            esperando.append({"contato": nome, "card": cid[:8] if cid else None, "horas_esperando": h,
                              "ultimo_do_time": quem[-1] if quem else None,
                              "luna_retoma_em": (luna.get(c["id"]) or {}).get("proximo_contato")})
    esperando.sort(key=lambda x: -x["horas_esperando"])
    print("chat: espera dispensada - %d encerrada(s), %d com retorno agendado" % (dispensadas["encerrada"], dispensadas["luna"]))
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
            "required": ["id", "assunto", "acao", "motivo", "secao", "chance_pct", "prioridade", "etapa_certa",
                         "motivo_etapa", "pos_venda", "tipos_pos_venda"],
            "properties": {"id": {"type": "string"}, "assunto": {"type": "string"}, "acao": {"type": "string"},
                           "motivo": {"type": "string"}, "secao": {"type": "string", "enum": list(SECOES_IA)},
                           "etapa_certa": {"type": "string", "enum": ["manter"] + list(ETAPAS_CRM)},
                           "motivo_etapa": {"type": "string"}, "pos_venda": {"type": "boolean"},
                           "tipos_pos_venda": {"type": "array", "items": {"type": "string", "enum": list(PV_ACAO)}},
                           "chance_pct": {"type": ["integer", "null"]}, "prioridade": {"type": "integer"}}}},
        "rodape": {"type": "string"},
        "aprendizados": {"type": "string"},
    },
}


def pensar(dados, turno, semanal, aprendizados, agora):
    sistema = open(PLAYBOOK, encoding="utf-8").read()
    if aprendizados:
        sistema += "\n\n## Seus aprendizados das semanas anteriores\n" + aprendizados
    rodada = {"manha": "Briefing da manhã (08h)", "noite": "Fechamento do dia (21h)"}[turno]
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


# --- formato (WhatsApp/OpenWA): 1 abertura curta + 1 mensagem por pessoa, comecando com @mencao ---

VENDA = SECOES[:5]  # ordem de trabalho; 'demais' e so arrumar o CRM
TOP_MANHA, TOP_NOITE, TOP_SEM_DONO, TOP_CHECAGEM = 5, 3, 3, 3
DIAS = ("seg", "ter", "qua", "qui", "sex", "sáb", "dom")


def _dia(agora):
    local = agora.astimezone(BRT)
    return "%s %s" % (DIAS[local.weekday()], local.strftime("%d/%m"))


def _marca(pessoa):
    """'@Ana': no WhatsApp vira mencao de verdade se o numero estiver em GESTOR_WHATSAPP (ver _para_whatsapp)."""
    return "@" + pessoa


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
                          "coluna": c["coluna"], "funil": c.get("funil"), "pv": c.get("pos_venda_dica"),
                          "horas": c.get("esperando_h"),
                          "motivo": "%s há %d dia%s" % (c["coluna"], c["dias_na_coluna"], "" if c["dias_na_coluna"] == 1 else "s")
                          if c.get("dias_na_coluna") is not None else c["coluna"]})
    for s in sem_card:
        itens.append({"id": s["id"], "tipo": "conversa", "cliente": s["contato"], "assunto": "sem card no CRM",
                      "valor": None, "secao": "novas", "dono": s.get("dono"), "puxar_de": None, "cards": None, "dias": 0,
                      "pv": s.get("pos_venda_dica"), "horas": s.get("horas_esperando"),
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
        saida.append(dict(it, secao=s, assunto=_limpo(r.get("assunto"), 30) or _limpo(it["assunto"], 30),
                          acao=_limpo(r.get("acao"), 70) or ("ler a conversa e responder" if it["tipo"] == "conversa"
                                                             else "abrir a conversa e definir o próximo passo"),
                          motivo=_limpo(r.get("motivo"), 50) or it["motivo"],
                          chance=max(0, min(100, int(ch))) if isinstance(ch, (int, float)) and ch > 0 else None,
                          prioridade=r["prioridade"] if isinstance(r.get("prioridade"), int) else -1,
                          etapa_certa=r.get("etapa_certa") if r.get("etapa_certa") in ETAPAS_CRM else None,
                          motivo_etapa=_limpo(r.get("motivo_etapa"), 70)))
    return saida


def pos_venda_da_ia(itens, ia, conversas_pv):
    """Bloco do dono pelo que a IA leu na conversa (`pos_venda`), nao pela etiqueta. A etiqueta so entra quando a IA nao
    avaliou o item (esqueceu) ou quando a candidata nao virou item (card nao acionavel): ai vale a dica."""
    por_id = {x.get("id"): x for x in ia or []}
    saida, vistos = [], set()
    for it in itens:
        pv = it.get("pv") or {}
        if pv:
            vistos.add(pv["contato"])
        r = por_id.get(it["id"])
        if not (r.get("pos_venda") if r else pv):
            continue
        tipos = [t for t in (r or {}).get("tipos_pos_venda") or [] if t in PV_ACAO] or pv.get("tipos") or ["Sem etiqueta"]
        saida.append({"contato": it["cliente"], "tipos": tipos, "card": pv.get("card"),
                      "embarque_em_dias": pv.get("embarque_em_dias"),
                      "horas_esperando": pv.get("horas_esperando") or it.get("horas")})
    return saida + [c for c in conversas_pv if c["contato"] not in vistos]


def _cliente(it):
    return " · ".join(x for x in ("*%s*" % _nome(it["cliente"]), it.get("assunto"), _reais(it.get("valor")),
                                  "%d%%" % it["chance"] if it.get("chance") else "") if x)


def _item(n, it):
    """2 linhas: quem/o que/quanto/chance e, embaixo, o que fazer (e por que)."""
    return ["%d. %s" % (n, _cliente(it)), "   → " + _nome(it["acao"]) + (" (%s)" % it["motivo"] if it.get("motivo") else "")]


def _titulo(t):
    """'📋 Na fila' -> '📋 *Na fila*': emoji fora do negrito, igual aos titulos fixos."""
    e, _, r = t.partition(" ")
    return "%s *%s*" % (e, r) if r and not e[0].isalnum() else "*%s*" % t


def _lista(titulo, lista, teto=10):
    """Uma linha so com os nomes, na ordem: '*Na fila* (7): Ana, Rui...'."""
    if not lista:
        return []
    ns = [_nome(x["cliente"]) + (" (%s)" % x["motivo"] if x["secao"] == "aguardar" else "") for x in lista]
    return ["%s (%d): %s%s" % (_titulo(titulo), len(ns), ", ".join(ns[:teto]), " e mais %d" % (len(ns) - teto) if len(ns) > teto else "")]


def bloco_pessoa(cabecalho, itens, titulo, top):
    """As `top` acoes de venda numeradas na ordem de trabalho (secao, depois prioridade); o resto em linhas de nomes.
    Nenhum cliente some."""
    por = defaultdict(list)
    for it in itens:
        por[it["secao"]].append(it)
    venda = sorted((it for s in VENDA for it in por[s]),
                   key=lambda x: (VENDA.index(x["secao"]), -x["prioridade"], -(x["dias"] or 0)))
    linhas = [cabecalho]
    if venda:
        linhas += ["", _titulo(titulo)]
        for n, it in enumerate(venda[:top], 1):
            linhas += _item(n, it)
    resto = _lista("📋 Na fila", venda[top:]) + _lista("🗂️ Só atualizar o CRM", por["demais"])
    for de in sorted({it["puxar_de"] for it in por["puxar"]}):
        resto += _lista("🤝 Puxar do %s, se tiver folga" % de, [it for it in por["puxar"] if it["puxar_de"] == de])
    resto += _lista("📅 Não abordar antes da data", por["aguardar"])
    return "\n".join(linhas + ([""] + resto if resto else []))


def montar_blocos(itens, atendentes, em_jogo, titulo="🎯 Prioridades, nesta ordem", top=TOP_MANHA):
    """Uma mensagem por atendente (quem tem mais, primeiro) e uma do 'Sem dono'. Cada cliente aparece uma vez."""
    por_dono = defaultdict(list)
    for it in itens:
        por_dono[it["dono"]].append(it)
    time_ = [a for a in atendentes if a.lower() not in EX_EQUIPE]
    pessoas = time_ + [p for p in por_dono if p and p not in time_]
    pessoas.sort(key=lambda p: -len(por_dono[p]))
    msgs = []
    for p in pessoas:
        if not por_dono[p]:
            msgs.append("%s · tudo em dia" % _marca(p))
            continue
        qtd = sum(it["secao"] != "aguardar" for it in por_dono[p])
        cab = " · ".join(x for x in (_marca(p), "%d cliente%s" % (qtd, "" if qtd == 1 else "s"),
                                     "%s em jogo" % _reais(em_jogo.get(p)) if _reais(em_jogo.get(p)) else "") if x)
        msgs.append(bloco_pessoa(cab, por_dono[p], titulo, top))
    if por_dono[None]:
        quem = " ".join(_marca(a) for a in time_)
        msgs.append(bloco_pessoa("🙋 *Sem dono* · %squem assumir troca o responsável no CRM" % (quem + ", " if quem else ""),
                                 por_dono[None], titulo, TOP_SEM_DONO))
    return msgs


MONITORAR_DIAS = 2  # card em Monitoramento: o time todo avalia o voo/preco a cada 2 dias (tarefa automatica da coluna)


def monitoramento_vencido(cards, avaliacoes, agora):
    """Cards em Monitoramento sem avaliacao ha MONITORAR_DIAS dias ou mais. `avaliacoes`: {quote_id: datetime da
    ultima tarefa de monitoramento concluida}. Sem avaliacao conta da entrada na coluna. Mais atrasado primeiro."""
    saida = []
    for k, c in cards.items():
        if c["coluna"] != "Monitoramento":
            continue
        ult = avaliacoes.get(k)
        dias = (agora - ult).days if ult else c.get("dias_na_coluna")
        if dias is None or dias >= MONITORAR_DIAS:
            saida.append({"cliente": c["cliente"], "dias": dias, "avaliado": bool(ult)})
    return sorted(saida, key=lambda x: -(x["dias"] or 0))


def linha_monitoramento(vencidos, noite=False):
    if not vencidos:
        return []
    if noite:
        return ["", "🔭 *Monitoramento sem check* (%d): %s. Começar amanhã por eles." % (
            len(vencidos), ", ".join(_nome(x["cliente"]) for x in vencidos))]
    nomes = ", ".join("%s (%s)" % (_nome(x["cliente"]), "há %d dias" % x["dias"] if x["avaliado"] else "nunca avaliado")
                      for x in vencidos)
    return ["", "🔭 *Monitoramento · todo o time* (%d): avaliar hoje o voo e o preço de %s. "
                "Ao avaliar, concluir a tarefa na Volly." % (len(vencidos), nomes)]


def irmas_para_concluir(tarefas):
    """A tarefa de monitoramento sai 1 por atendente, ligadas pelo group_id: se alguem concluiu, as outras do grupo
    ficam pendentes e um segundo atendente refaria a mesma busca. Devolve os ids a concluir."""
    grupos = defaultdict(list)
    for t in tarefas:
        if t.get("group_id") and "monitor" in (t.get("title") or "").lower():
            grupos[t["group_id"]].append(t)
    return [t["id"] for ts in grupos.values() if any(t["status"] == "concluida" for t in ts)
            for t in ts if t["status"] != "concluida"]


def sincronizar_monitoramento(aplicar):
    """21h: da baixa nas tarefas de monitoramento cujo par ja foi concluido. Unica escrita do gestor na Volly
    (pedido do Lucas, 08/12/2026): so mexe em status de tarefa, nunca em card do CRM."""
    v = Volly()
    ids = irmas_para_concluir(v._tab("team_tasks", "id,group_id,status,title", {"source_quote_id": "not.is.null"}))
    if ids and aplicar:
        v._mf._requisitar(v._mf.cfg.supabase_url + "/rest/v1/team_tasks?id=in.(%s)" % ",".join(ids), "PATCH",
                          {"status": "concluida"}, {"Content-Type": "application/json", "Prefer": "return=minimal"})
    return len(ids)


def avaliacoes_monitoramento():
    """{quote_id: datetime} da ultima tarefa de monitoramento concluida (tarefas geradas pela coluna)."""
    ult = {}
    for t in Volly()._tab("team_tasks", "source_quote_id,updated_at,title",
                          {"status": "eq.concluida", "source_quote_id": "not.is.null"}):
        d = _ts(t.get("updated_at"))
        if d and "monitor" in (t.get("title") or "").lower() and (t["source_quote_id"] not in ult or d > ult[t["source_quote_id"]]):
            ult[t["source_quote_id"]] = d
    return ult


def abertura_manha(agora, frase, itens, agenda_luna, monitorar=()):
    """Abertura das 08h, em codigo: onde esta a venda hoje (leads >= 60%, maior valor esperado primeiro) e a ordem."""
    quentes = sorted((it for it in itens if (it.get("chance") or 0) >= 60 and it["secao"] in VENDA),
                     key=lambda x: (-x["chance"] * float(x.get("valor") or 0), -x["chance"]))
    linhas = ["☀️ *Bom dia, time* · %s" % _dia(agora)] + ([frase] if frase else [])
    if quentes:
        total = _reais(sum(float(x.get("valor") or 0) for x in quentes))
        linhas += ["", "💰 *Onde está a venda hoje* (%d quente%s%s):" % (len(quentes), "" if len(quentes) == 1 else "s",
                                                                   ", " + total if total else ""),
                   ", ".join("%s %d%% (%s)" % (_nome(x["cliente"]), x["chance"], x["dono"] or "sem dono") for x in quentes[:6])
                   + (" e mais %d" % (len(quentes) - 6) if len(quentes) > 6 else "")]
    linhas += ["", "📌 *Ordem para todos*: fechar quem já está encaminhado > negociação de propostas enviadas > cotação nova > follow-up frio > monitoramento. Cliente que respondeu e espera conta como negociação."]
    linhas += linha_monitoramento(monitorar)
    hoje = agora.astimezone(BRT).strftime("%d/%m")
    n = sum((x.get("proximo_contato") or "").startswith(hoje) for x in agenda_luna or [])
    if n:
        linhas.append("Luna faz %d follow-up%s hoje: não repita o toque dela." % (n, "" if n == 1 else "s"))
    return "\n".join(linhas)


PV_ITENS, PV_ESPERA_MEIO_H = 6, 2


def _quando(dias):
    """dias ate o embarque -> 'em 5h' / 'amanhã' / 'em 3 dias'."""
    return "em %dh" % max(1, round(dias * 24)) if dias < 1 else "amanhã" if dias < 2 else "em %d dias" % int(dias)


def bloco_pos_venda(cards, conversas, turno="manha"):
    """Mensagem do pos-venda do dono do negocio, 100% em codigo: pedidos de cliente em conversa (por tipo,
    quem espera ha mais tempo primeiro). Embarque/check-in/viajando ficam de fora: o dono acompanha no CRM.
    `cards`/`turno` ficam na assinatura so p/ nao mexer nos chamadores. Vazio = ''."""
    pedidos = sorted(conversas, key=lambda c: (c.get("horas_esperando") is None, -(c.get("horas_esperando") or 0)))
    if not pedidos:
        return ""
    linhas = ["🛎️ *Pós-venda*" + (" · %s" % _marca(POS_VENDA_DONO) if POS_VENDA_DONO else "") + " · clientes pedindo"]
    for n, c in enumerate(pedidos[:PV_ITENS], 1):
        tipos = " + ".join(c["tipos"])
        acao = "ver o pedido, responder e pôr a etiqueta PV do tipo" if c["tipos"] == ["Sem etiqueta"] \
            else PV_ACAO[next(t for t in c["tipos"] if t in PV_ACAO)]
        esp = " · esperando há %dh" % round(c["horas_esperando"]) if c.get("horas_esperando") else ""
        emb = " · embarca %s" % _quando(c["embarque_em_dias"]) if c.get("embarque_em_dias") is not None \
            and c["embarque_em_dias"] <= 7 else ""
        linhas += ["%d. *%s* · %s · %s%s%s" % (n, c["contato"], c.get("card") or "sem card no pós-venda", tipos, esp, emb),
                   "   → " + _nome(acao)]
    if len(pedidos) > PV_ITENS:
        linhas.append("📋 *Na fila* (%d): %s" % (len(pedidos) - PV_ITENS, ", ".join(c["contato"] for c in pedidos[PV_ITENS:])))
    return "\n".join(linhas)


ESPERA_NOVA_H, ESPERA_H, TETO_H, ITENS_POR_PESSOA, QUENTE_PCT = 2, 3, 48, 5, 60


def divergencias_funil(itens):
    """Card do Funil Comercial cuja coluna no CRM nao bate com a etapa que a conversa mostra (`etapa_certa`, lida
    pela IA). O card do CRM e quem acompanha o cliente; o VollyChat nao entra. Devolve [{dono, cliente, acao}]."""
    return [{"dono": it["dono"], "cliente": it["cliente"],
             "acao": "mover de %s para %s (%s)" % (it["coluna"], it["etapa_certa"], it.get("motivo_etapa") or it["motivo"])}
            for it in itens if it["tipo"] == "card" and it.get("funil") == "Funil Comercial"
            and it.get("etapa_certa") and it["etapa_certa"] != it["coluna"]]


def anexar_funil(blocos, difs):
    """Poe 'Funil: card do CRM x conversa' no fim da mensagem de cada dono (ou numa mensagem so dele)."""
    por = defaultdict(list)
    for d in difs:
        por[d["dono"]].append(d)
    for dono, ds in por.items():
        linhas = ["🧭 *Funil: card do CRM x conversa* (%d)" % len(ds)] + \
                 ["• *%s*: %s" % (_nome(d["cliente"]), d["acao"]) for d in sorted(ds, key=lambda d: d["cliente"])]
        cab = _marca(dono) if dono else "🙋 *Sem dono*"
        i = next((k for k, b in enumerate(blocos) if b.startswith(cab)), None)
        if i is None:
            blocos.append("\n".join([cab + " · funil", ""] + linhas))
        else:
            blocos[i] += "\n\n" + "\n".join(linhas)
    return blocos


def quentes_da_manha(hist, cards, agora):
    """Leads que a IA deu como quentes no briefing de hoje e que seguem abertos no CRM, com a acao e o motivo da manha
    e se o card andou de coluna desde entao (parado = nao andou): o que cobrar as 13h e 17h."""
    hoje = agora.astimezone(BRT).date()
    manha = next((h for h in hist if h.get("turno") == "manha" and _ts(h["criado_em"]).astimezone(BRT).date() == hoje), None)
    if not manha:
        return []
    h_manha = (agora - _ts(manha["criado_em"])).total_seconds() / 3600
    por_id = {c["id"]: c for c in cards.values()}
    saida = []
    for p in manha.get("previsoes") or []:
        c = por_id.get(p.get("quote_id"))
        if c and (p.get("chance_pct") or 0) >= QUENTE_PCT:
            saida.append({"cliente": c["cliente"], "chance": p["chance_pct"], "dono": c.get("responsavel"),
                          "titulo": c.get("titulo"), "valor": c.get("valor"), "coluna": c.get("coluna"),
                          "acao": p.get("acao"), "motivo": p.get("motivo"), "parado": not _andou(c, h_manha)})
    return saida


def _placar(mov, cards, desde):
    """'2 aprovados (R$ 8 mil) · 3 cards novos · 4 andaram de etapa · 1 perdido' desde o bom dia; vazio = ''."""
    if not mov:
        return ""
    apr = mov.get("aprovados") or []
    andou = sum(_andou(c, desde) for c in cards.values())
    v = _reais(sum(float(x.get("valor") or 0) for x in apr))
    return " · ".join(x for x in (
        "%d aprovado%s%s" % (len(apr), "" if len(apr) == 1 else "s", " (%s)" % v if v else "") if apr else "",
        ("1 card novo" if len(mov.get("cards_novos") or []) == 1 else "%d cards novos" % len(mov["cards_novos"]))
        + (" (%s)" % ", ".join(_nome(x["cliente"]) for x in mov["cards_novos"][:3]) if all(x.get("cliente") for x in mov["cards_novos"]) else "")
        if mov.get("cards_novos") else "",
        "%d andaram de etapa" % andou if andou > 1 else "1 andou de etapa" if andou else "",
        "%d perdido%s" % (len(mov["perdidos"]), "" if len(mov["perdidos"]) == 1 else "s") if mov.get("perdidos") else "") if x)


def _andou(c, desde):
    """Card que mudou de coluna desde o bom dia (cotacao que acabou de chegar nao conta como avanco)."""
    h = c.get("horas_na_coluna")
    return bool(desde and h is not None and c.get("coluna") != "Aguardando Atendimento" and h < desde)


# Etapa -> tarefa do consultor (as da secao "A etapa certa do card" do playbook): a checagem nao usa IA
TAREFA_ETAPA = {"Emissão": "fechar hoje: pagamento, dados dos passageiros e bilhete",
                "Negociação": "tratar a objeção e combinar a data de retorno",
                "Proposta Enviada": "confirmar que recebeu e perguntar se atende",
                "Follow-up · Sem resposta": "fazer um toque pessoal: pergunta curta, áudio ou ligação",
                "Em Cotação": "enviar a cotação"}
ORDEM_ETAPA = {"Emissão": 0, "Negociação": 1, "Proposta Enviada": 2, "Follow-up · Sem resposta": 3, "Em Cotação": 4}


def vender_hoje(cards):
    """Cards do Funil Comercial em que ainda da para vender hoje, sem IA: Emissao sempre; Negociacao e
    Proposta Enviada parados ha 1 dia ou mais; qualquer etapa com tarefa e follow-up de hoje ou atrasado. Fora: retorno
    combinado (a Luna agendou a pedido do cliente ou de atendente: ninguem fala antes). Emissao primeiro, depois valor."""
    saida = []
    for c in cards.values():
        if c.get("funil", "Funil Comercial") != "Funil Comercial" or c["coluna"] not in TAREFA_ETAPA:
            continue
        luna = c.get("followup_da_luna") or {}
        if luna and luna.get("quem_agendou") != "Luna decidiu":
            continue
        venc = (c.get("followup") or "").startswith(("hoje", "atrasado"))
        if c["coluna"] == "Emissão" or venc or (
                c["coluna"] in ("Negociação", "Proposta Enviada") and (c.get("dias_na_coluna") or 0) >= 1):
            saida.append(c)
    return sorted(saida, key=lambda c: (ORDEM_ETAPA[c["coluna"]], -float(c.get("valor") or 0)))


def _parado(c):
    d, h = c.get("dias_na_coluna"), c.get("horas_na_coluna")
    return "há %d dia%s" % (d, "" if d == 1 else "s") if d else "há %dh" % h if h is not None else ""


def _luna_hoje(agenda_luna, agora):
    """Follow-ups da Luna ainda por vir hoje (proximo_contato 'dd/mm HH:MM')."""
    local = agora.astimezone(BRT).strftime("%d/%m %H:%M")
    return sum(x.get("proximo_contato", "")[:5] == local[:5] and x["proximo_contato"] >= local for x in agenda_luna or [] if x.get("proximo_contato"))


def checagem(cards, esperando, conversas_pv=(), turno="meio", quentes=(), agora=None, mov=None, em_jogo=None,
             monitorar=(), desde_h=None, agenda_luna=()):
    """Checagem das 13h (meio) e das 17h (tarde), sem IA, numa mensagem so (+ pos-venda do dono). Abertura: dinheiro em
    aberto, o que da para vender hoje e o placar desde o bom dia. Por atendente: cards para vender hoje (Emissao,
    Negociacao, Proposta parada...), cliente esperando ha 3h+ e cotacao nova parada ha 2h+ (so ate 48h; acima e
    follow-up, vai no briefing), quentes da manha que nao andaram, monitoramento do time todo e o que andou. Card sem
    responsavel vai para o bloco "Sem dono", que marca os atendentes. `desde_h`: horas desde o bom
    dia. Devolve [mensagem, pos-venda] ou None se nao ha nada pendente."""
    por_id = {c["id"]: c for c in cards.values()}
    itens, vistos = defaultdict(list), set()

    def dono(nome):
        # so atendente recebe a tarefa (o dono do negocio e ex-equipe ficam de fora); o resto vai para "Sem dono"
        return _responsavel(nome) if nome not in ("celular", "ex-membro") else None

    for e in esperando:
        if not ESPERA_H <= e["horas_esperando"] <= TETO_H:
            continue
        card = por_id.get(e.get("card"))
        if card:
            vistos.add(card["id"])
        quem = e.get("ultimo_do_time") or ""
        itens[dono((card or {}).get("responsavel") or (quem[7:-1] if quem.startswith("EQUIPE(") else None))].append((
            e["horas_esperando"], _completo(e.get("contato")), (card or {}).get("titulo") or "sem card no CRM",
            "cliente esperando", (card or {}).get("valor")))
    for c in cards.values():
        h = c.get("horas_na_coluna")
        if c["coluna"] == "Aguardando Atendimento" and c["id"] not in vistos and h is not None \
                and ESPERA_NOVA_H <= h <= TETO_H:
            itens[dono(c.get("responsavel"))].append((h, c["cliente"], c.get("titulo") or "cotação nova",
                                                      "cotação nova parada", c.get("valor")))
    hot = defaultdict(list)
    for q in quentes:
        if q.get("parado", True):
            hot[dono(q.get("dono"))].append(q)
    pipe = defaultdict(list)  # vender hoje; o cliente pode aparecer tambem em "esperando" ou nos quentes
    for c in vender_hoje(cards):
        pipe[dono(c.get("responsavel"))].append(c)
    pv = [c for c in conversas_pv if (c.get("horas_esperando") or 0) >= PV_ESPERA_MEIO_H]
    if not itens and not hot and not pipe and not pv:
        return None

    time_ = [a for a in ATENDENTES if a.lower() not in EX_EQUIPE]

    tarde = turno == "tarde"
    n_esp = sum(it[3] == "cliente esperando" for ls in itens.values() for it in ls)
    n_cot = sum(it[3] == "cotação nova parada" for ls in itens.values() for it in ls)
    n_hot = sum(len(v) for v in hot.values())
    n_pipe = sum(len(v) for v in pipe.values())
    resumo = [x for x in ("%d esperando resposta" % n_esp if n_esp else "", "%d cotação nova parada" % n_cot if n_cot else "",
                          "%d para vender hoje" % n_pipe if n_pipe else "",
                          "%d quente%s da manhã sem avanço" % (n_hot, "" if n_hot == 1 else "s") if n_hot else "") if x]
    abertura = ["%s *Checagem %s*%s" % ("⏳" if tarde else "⏰", "17h" if tarde else "13h", " · " + _dia(agora) if agora else "")]
    aberto = sum(float(c.get("valor") or 0) for c in cards.values() if c.get("funil", "Funil Comercial") == "Funil Comercial")
    hoje_r = sum(float(c.get("valor") or 0) for ls in pipe.values() for c in ls)
    dinheiro = [x for x in (_reais(aberto) + " em aberto no funil" if _reais(aberto) else "",
                            _reais(hoje_r) + " para vender hoje" if _reais(hoje_r) else "") if x]
    if dinheiro:
        abertura.append("💰 *Em jogo*: " + " · ".join(dinheiro))
    placar = _placar(mov, cards, desde_h)
    if placar:
        abertura.append("📊 *Desde o bom dia*: " + placar)
    if resumo:
        abertura.append("⏳ *Pendências agora*: " + " · ".join(resumo))
    n_luna = _luna_hoje(agenda_luna, agora) if agora else 0
    if n_luna:
        abertura.append("🤖 *Luna* ainda faz %d follow-up%s hoje: não repita o toque dela." % (n_luna, "" if n_luna == 1 else "s"))
    abertura += linha_monitoramento(monitorar)  # todo o time avalia: sem dono por cliente
    abertura += ["", "Última janela do dia: zere quem espera, dê o último toque nos quentes (a Luna só vai até 19h30) e "
                     "deixe o que não fechar com data de retorno no CRM." if tarde
                 else "Ordem: fechar > negociação e proposta > cotação nova > follow-up frio > monitoramento. Cliente esperando 3h+ ou cotação nova parada 2h+: responda antes de seguir a lista."]

    em_jogo = em_jogo or {}
    andou = defaultdict(list)  # reconhecimento: o que cada um fez andar desde o bom dia
    for x in (mov or {}).get("aprovados") or []:
        andou[dono(x.get("responsavel"))].append("%s (aprovado)" % _nome(x["cliente"]))
    for c in cards.values():
        if _andou(c, desde_h):
            andou[dono(c.get("responsavel"))].append("%s (%s)" % (_nome(c["cliente"]), c["coluna"]))

    def pessoas_com_algo(p):
        return itens[p] or hot[p] or pipe[p]

    blocos, em_dia = [], []
    pessoas = sorted(set(itens) | set(hot) | set(pipe) | set(time_),
                     key=lambda p: (p is None, -len(itens[p]) - len(hot[p]) - len(pipe[p])))
    for pessoa in pessoas:
        if pessoa and not pessoas_com_algo(pessoa):
            extra = "; ".join(x for x in ("%s em jogo" % _reais(em_jogo.get(pessoa)) if _reais(em_jogo.get(pessoa)) else "",
                                          "andou: " + ", ".join(andou[pessoa][:4]) if andou[pessoa] else "") if x)
            if extra:
                em_dia.append("%s (%s)" % (_marca(pessoa), extra))
            continue
        unicos, nomes = [], set()  # o mesmo cliente com 2 cards/conversas aparece 1 vez (a espera mais longa)
        for it in sorted(itens[pessoa], key=lambda x: -x[0]):
            if it[1].lower() not in nomes:
                nomes.add(it[1].lower())
                unicos.append(it)
        quem = " ".join(_marca(a) for a in time_)
        cab = _marca(pessoa) if pessoa else "🙋 *Sem dono* · %squem assumir responde" % (quem + ", " if quem else "")
        n_p = len(unicos) + len(hot[pessoa]) + len(pipe[pessoa])
        cab = " · ".join(x for x in (cab, "%d pendência%s" % (n_p, "" if n_p == 1 else "s"),
                                     "%s em jogo" % _reais(em_jogo.get(pessoa)) if pessoa and _reais(em_jogo.get(pessoa)) else "") if x)
        linhas = [cab]
        if pipe[pessoa]:
            linhas += ["", "💰 *Onde dá para vender hoje*"]
            for n, c in enumerate(pipe[pessoa][:TOP_CHECAGEM], 1):
                fu = c.get("followup") or ""
                luna = (c.get("followup_da_luna") or {}).get("proximo_contato")
                linhas += ["%d. %s" % (n, " · ".join(x for x in ("*%s*" % _nome(c["cliente"]), c.get("titulo"), _reais(c.get("valor"))) if x)),
                           "   → %s (%s)" % (_nome(TAREFA_ETAPA[c["coluna"]]), " · ".join(x for x in (
                               "%s %s" % (c["coluna"], _parado(c)) if _parado(c) else c["coluna"],
                               "follow-up atrasado" if fu.startswith("atrasado") else "follow-up hoje" if fu == "hoje" else "",
                               "Luna retoma %s" % luna if luna else "") if x))]
            if len(pipe[pessoa]) > TOP_CHECAGEM:
                linhas.append("📋 *Na fila* (%d): %s" % (len(pipe[pessoa]) - TOP_CHECAGEM, ", ".join(
                    _nome(c["cliente"]) for c in pipe[pessoa][TOP_CHECAGEM:])))
        acao = "Assumir e responder" if pessoa is None else "Responder agora"
        if unicos:
            linhas += ["", "🔴 *Responder agora*"]
        for n, (h, cli, assunto, tipo, valor) in enumerate(unicos[:ITENS_POR_PESSOA], 1):
            linhas += ["%d. %s" % (n, " · ".join(x for x in ("*%s*" % cli, assunto, _reais(valor)) if x)),
                       "   → %s (%s há %dh)" % (acao, tipo, h)]
        if len(unicos) > ITENS_POR_PESSOA:
            linhas.append("📋 *Na fila* (%d): %s" % (len(unicos) - ITENS_POR_PESSOA, ", ".join(x[1] for x in unicos[ITENS_POR_PESSOA:])))
        if hot[pessoa]:
            qs = sorted(hot[pessoa], key=lambda q: (-q["chance"] * float(q.get("valor") or 0), -q["chance"]))
            linhas += ["", "🔥 *Quentes da manhã sem avanço*" + (" · último toque hoje" if tarde else "")]
            for n, q in enumerate(qs[:TOP_CHECAGEM], 1):
                linhas += ["%d. %s" % (n, " · ".join(x for x in ("*%s*" % _nome(q["cliente"]), q.get("titulo"), _reais(q.get("valor")),
                                                                  "%d%%" % q["chance"]) if x)),
                           "   → " + (_nome(q["acao"]) + (" (%s)" % q["motivo"] if q.get("motivo") else "") if q.get("acao")
                                      else "Fechar ou marcar o próximo passo com data" if tarde else "Confirmar o próximo passo ainda hoje")]
            if len(qs) > TOP_CHECAGEM:
                linhas.append("🔥 *Também quentes* (%d): %s" % (len(qs) - TOP_CHECAGEM, ", ".join(
                    "%s %d%%" % (_nome(q["cliente"]), q["chance"]) for q in qs[TOP_CHECAGEM:])))
        if pessoa and andou[pessoa]:
            linhas += ["", "✅ *Andou desde o bom dia*: " + ", ".join(andou[pessoa][:8])
                       + (" e mais %d" % (len(andou[pessoa]) - 8) if len(andou[pessoa]) > 8 else "")]
        blocos.append("\n".join(linhas))
    if em_dia:
        blocos.append("✅ *Sem pendência*: " + " · ".join(em_dia))
    pv_msg = bloco_pos_venda([], pv)
    return ["\n\n".join(["\n".join(abertura)] + blocos)] + ([pv_msg] if pv_msg else [])


def validar(saida):
    """Saida da IA e dado nao confiavel: topo obrigatorio, topo/rodape com teto. Os itens so valem para ids
    que o codigo montou (aplicar_ia) e as previsoes saem deles (previsoes_dos_itens)."""
    topo = (saida.get("topo") or "").strip()
    if not topo:
        raise ValueError("IA devolveu topo vazio")
    return topo[:1500], (saida.get("rodape") or "").strip()[:2500], saida.get("itens") or [], \
        (saida.get("aprendizados") or "").strip()


def previsoes_dos_itens(itens):
    return [{"quote_id": it["id"], "cliente": it["cliente"], "chance_pct": it["chance"], "motivo": it["motivo"],
             "acao": it.get("acao")}  # acao: as checagens das 13h/17h cobram o que a manha mandou fazer
            for it in itens if it["tipo"] == "card" and it.get("chance")]


def partes(texto, limite=3400):
    """Telegram e OpenWA cortam em 4096: divide nas linhas em branco, sem cortar nada. Texto em blocos separados
    por ━ (monitor de precos) divide entre os blocos, para nao partir um cliente no meio."""
    out = [""]
    for p in re.split(r"\n\n(?=━)" if "\n\n━" in texto else r"\n\n", texto):
        if out[-1] and len(out[-1]) + 2 + len(p) > limite:
            out.append("")
        out[-1] = out[-1] + "\n\n" + p if out[-1] else p
    return [x for x in out if x]


# --- entrega e historico ---------------------------------------------

WA_PAUSA_S = (25, 50)  # segundos entre mensagens no WhatsApp (sorteado a cada envio)


# copia do Mac: falha ja no envio (parte do grupo pode ter recebido) -> o runner NAO repete, senao duplica
FALHOU_NO_ENVIO = 3


class EntregaFalhouError(Exception):
    pass


def _para_whatsapp(texto):
    """'@Ana' -> '@5584...' + mentions: o WhatsApp so marca a pessoa com o numero no texto e em `mentions`.
    Nome sem numero em GESTOR_WHATSAPP fica como texto '@Ana'."""
    mencoes = []
    for nome, fone in FONES.items():
        texto, n = re.subn(r"@%s\b" % re.escape(nome), "@" + fone, texto)
        if n:
            mencoes.append(fone + "@c.us")
    return texto, mencoes


WA_TENTATIVAS = 3   # conexao com o OpenWA: tentativas antes de cair no Telegram
WA_ESPERA_CONEXAO_S = 20
WA_PAINEL = (os.environ.get("PAINEL_WEB_URL") or "https://lf-viagens-admin.vercel.app").rstrip("/") + "/api/whatsapp/enviar"
_wa_pelo_painel = False  # esta maquina nao conecta no OpenWA: o resto da rodada vai direto pelo painel


def _enviar_openwa(req, sessao):
    """Envia ao OpenWA. Se a conexao nem abriu (urlopen error: timeout, recusada, DNS), tenta pelo painel: parte das
    maquinas do Actions nao conecta na VPS, e repetir da mesma maquina nao resolve (16/12/2026). Nada chegou ao
    servidor, entao repetir nao duplica. HTTPError (o servidor respondeu) e timeout de leitura (pode ter enviado)
    sobem na hora."""
    global _wa_pelo_painel
    for n in range(1, WA_TENTATIVAS + 1):
        alvo = req if not _wa_pelo_painel else urllib.request.Request(WA_PAINEL, data=req.data, headers={
            "content-type": "application/json", "x-api-key": req.get_header("X-api-key"), "x-openwa-session": sessao})
        try:
            return urllib.request.urlopen(alvo, timeout=30).read()
        except urllib.error.URLError as e:
            if isinstance(e, urllib.error.HTTPError) or n == WA_TENTATIVAS:
                raise
            if _wa_pelo_painel:
                time.sleep(WA_ESPERA_CONEXAO_S)
            _wa_pelo_painel = True


def entregar(mensagens, so_whatsapp=False):
    """Lista de mensagens (abertura + 1 por pessoa). WhatsApp do time pelo OpenWA quando configurado, cada pessoa
    marcada na sua; senao (ou se falhar) Telegram. so_whatsapp: copia do Mac - nunca cai no Telegram (a nuvem ja
    manda la; cairia em duplicidade)."""
    url, sessao, chave, grupo = (os.environ.get(k, "") for k in (
        "OPENWA_URL", "OPENWA_SESSION_ID", "OPENWA_API_KEY", "WHATSAPP_GRUPO_TIME"))
    aviso = ""
    if url and sessao and chave and grupo:
        try:
            for i, parte in enumerate(p for m in mensagens for p in partes(m)):  # OpenWA recusa (400) texto acima de 4096
                if i:  # intervalo humano e irregular entre mensagens: rajada no grupo parece disparo e o WhatsApp bloqueia
                    time.sleep(random.uniform(*WA_PAUSA_S))
                texto, mencoes = _para_whatsapp(parte)
                req = urllib.request.Request(
                    "%s/api/sessions/%s/messages/send-text" % (url.rstrip("/"), sessao),
                    data=json.dumps(dict({"chatId": grupo, "text": texto}, **({"mentions": mencoes} if mencoes else {}))).encode(),
                    headers={"content-type": "application/json", "x-api-key": chave})
                _enviar_openwa(req, sessao)
            return "whatsapp", None
        except Exception as e:
            aviso = "⚠️ WhatsApp falhou (%s), enviado aqui.\n\n" % str(e)[:120]
            if so_whatsapp:
                return None, str(e)[:200]
    if so_whatsapp:
        return None, "OpenWA nao configurado (OPENWA_URL/SESSION_ID/API_KEY/WHATSAPP_GRUPO_TIME)"
    for parte in [aviso.strip()] * bool(aviso) + [p for m in mensagens for p in partes(m)]:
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
    ap.add_argument("--turno", choices=("manha", "meio", "tarde", "noite"),
                    help="padrao: pela hora de Brasilia; meio (13h) e tarde (17h) = checagens sem IA")
    ap.add_argument("--semanal", action="store_true", help="forca a autoavaliacao (padrao: sabado a noite)")
    ap.add_argument("--plano", action="store_true", help="chama a IA e imprime, sem enviar nem gravar")
    ap.add_argument("--dados", action="store_true", help="so imprime o JSON coletado, sem IA")
    ap.add_argument("--copia-whatsapp", action="store_true",
                    help="teste: gera como o normal e manda SO pelo OpenWA; nao grava historico nem cai no Telegram")
    a = ap.parse_args()

    agora = dt.datetime.now(dt.timezone.utc)
    local = agora.astimezone(BRT)
    turno = a.turno or ("manha" if local.hour < 12 else "meio" if local.hour < 16 else "tarde" if local.hour < 19 else "noite")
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

    if turno in ("meio", "tarde"):  # sem IA e sem historico: nao gasta OpenAI nem desloca a janela das outras rodadas
        try:  # falha aqui nao derruba a checagem
            monitorar = monitoramento_vencido(cards, avaliacoes_monitoramento(), agora)
        except Exception as e:
            monitorar = []
            print("aviso: monitoramento nao lido (%s)" % str(e)[:200])
        # placar/"andou" so contam a partir do bom dia de hoje; sem ele (falhou), a janela seria a de ontem
        de_manha = hist and hist[0].get("turno") == "manha" and ultima.astimezone(BRT).date() == local.date()
        msgs = checagem(cards, esperando, conversas_pv, turno, quentes_da_manha(hist, cards, agora), agora,
                        mov if de_manha else None, dados["em_jogo_por_pessoa"], monitorar,
                        (agora - desde).total_seconds() / 3600 if de_manha else None, agenda_luna)
        if not msgs:
            print("checagem: nada pendente, nada enviado")
            return
        if not NO_ACTIONS:
            print("\n" + "\n\n=====\n\n".join(msgs))
        if a.plano:
            print("--plano: nada enviado.")
            return
        canal, erro = entregar(msgs, so_whatsapp=a.copia_whatsapp)
        print("entrega:", canal or "FALHOU (%s)" % erro)
        if not canal and a.copia_whatsapp:
            sys.exit(FALHOU_NO_ENVIO)
        if not canal:
            raise EntregaFalhouError(erro)
        return

    topo, rodape, itens_ia, novos_aprendizados = validar(pensar(dados, turno, semanal, aprendizados, agora))
    conversas_pv = pos_venda_da_ia(itens, itens_ia, conversas_pv)
    itens = aplicar_ia(itens, itens_ia)
    previsoes = previsoes_dos_itens(itens)
    if turno == "manha":
        try:  # falha aqui nao derruba o bom dia
            monitorar = monitoramento_vencido(cards, avaliacoes_monitoramento(), agora)
        except Exception as e:
            monitorar = []
            print("aviso: monitoramento nao lido (%s)" % str(e)[:200])
        abertura = abertura_manha(agora, topo, itens, agenda_luna, monitorar)
        blocos = montar_blocos(itens, ATENDENTES, dados["em_jogo_por_pessoa"])
    else:
        abertura = "\n\n".join(x for x in ("🌙 *Fechamento do dia* · %s\n%s" % (_dia(agora), topo), rodape) if x)
        try:  # antes de fechar o dia: um atendente checou -> a tarefa do outro sai como checada
            n = sincronizar_monitoramento(aplicar=not a.plano)
            print("monitoramento: %d tarefa(s) do par %s" % (n, "a concluir (--plano)" if a.plano else "concluida(s)"))
            abertura += "\n".join(linha_monitoramento(monitoramento_vencido(cards, avaliacoes_monitoramento(), agora), noite=True))
        except Exception as e:
            print("aviso: monitoramento nao sincronizado (%s)" % str(e)[:200])
        blocos = montar_blocos(itens, ATENDENTES, dados["em_jogo_por_pessoa"], "🎯 Amanhã começa por", TOP_NOITE)
        try:  # revisao de etapas so na noite; falha aqui nao derruba o fechamento do dia
            difs = divergencias_funil(itens)
            numeros["funil_divergencias"] = len(difs)
            blocos = anexar_funil(blocos, difs)
        except Exception as e:
            print("aviso: revisao do funil falhou (%s)" % str(e)[:200])
    pv_msg = bloco_pos_venda(list(pos_venda.values()), conversas_pv, turno)
    msgs = [abertura] + blocos + ([pv_msg] if pv_msg else [])
    mensagem = "\n\n".join(msgs)  # historico
    if not NO_ACTIONS:  # repo do Actions e publico: mensagem tem nome de cliente
        print("\n" + "\n\n=====\n\n".join(msgs) + "\n\nprevisoes: " + json.dumps(previsoes, ensure_ascii=False))
        if novos_aprendizados:
            print("\naprendizados:\n" + novos_aprendizados)
    if a.plano:
        print("--plano: nada enviado, nada gravado.")
        return

    if a.copia_whatsapp:
        canal, erro = entregar(msgs, so_whatsapp=True)
        print("copia-whatsapp:", canal or "FALHOU (%s)" % erro, "- nada gravado")
        if not canal:
            sys.exit(FALHOU_NO_ENVIO)
        return
    canal, erro = entregar(msgs)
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
