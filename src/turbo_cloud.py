"""Espelho da gestao do Turbo (Clube LATAM Pass + Turbo, Livelo -> LATAM) no painel.

Tudo vem da Volly, so leitura: conta LATAM (clube, saldo, CPFs usados/limite),
conta Livelo do mesmo titular (saldo, CPM) e as transferencias Livelo -> LATAM
dos ultimos 12 meses. A tela /turbo monta o ciclo mensal a partir dessas
transferencias - ninguem precisa marcar "transferido" a mao.

Liberacao de CPF: vem da aba de CPFs da Volly (tabela cpf_usage_log), que guarda
cada CPF usado com a data em que volta (LATAM: 12 meses moveis; Smiles: 01/01).
O total ativo bate com o cpf_used de cada conta.
"""

import calendar
import datetime
import math
import unicodedata

import alertas
import supabase_rest

LIMITE_CPF_PADRAO = 25  # Volly usa 25 nas contas que tem limite preenchido

# Ciclo do Clube LATAM Pass Max (regulamento p/ adesoes desde 21/09/2026): 3 meses de
# transferencia pagando 1 mensalidade. Assina no dia 26 e transfere no mes da adesao (1o);
# transfere no mes seguinte e cancela o CARTAO antes da 2a cobranca (dia 26); a cobranca
# falha, a LATAM tenta por 12 dias e cancela no 13o (4.5.3-4.5.6) - o 3o mes e a
# transferencia nos dias 1-6 do mes seguinte, dentro dessa tolerancia. O 3o e o unico
# incerto: o regulamento deixa pausar o beneficio com a cobranca pendente (4.5.4).
LOTE = 100_000           # pontos Livelo/mes: 30% de 100k = teto de 30k bonus/mes civil (9.1)
BONUS = 0.30             # Max sem Itau (com Itau 35%, mas o teto continua 30k)
TETO_BONUS = 30_000
MESES_CICLO = 3          # 1o e 2o pagos pela 1a mensalidade; 3o na tolerancia da cobranca
MENSALIDADE = 356.80
MULTA = round(0.10 * 2 * MENSALIDADE, 2)   # fidelidade 90 dias: 10% das 2 restantes (15.5.2), quitar antes de reassinar
MILHAS_CLUBE = 10_000    # milhas mensais do Max, so a 1a mensalidade
DIA_ASSINAR = 26         # 2a cobranca dia 26 -> tolerancia ate ~dia 7 do 3o mes
TOLERANCIA_DIAS = 11     # ultimo dia seguro do 3o mes: cobranca + 11 (cancela sozinho no 13o dia)
HORIZONTE_DIAS = 90      # CPFs que liberam ate aqui contam como livres
AVISO_DIAS = 2           # avisa no Telegram quando o prazo esta a 2 dias ou menos

MILHAS_MES = int(min(LOTE * (1 + BONUS), LOTE + TETO_BONUS))   # 130k
MILHAS_CICLO = MESES_CICLO * MILHAS_MES + MILHAS_CLUBE         # 400k
CUSTO_CICLO = MENSALIDADE + MULTA
MES_ABREV = ("jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez")


def _nome(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
    return " ".join(s.upper().split())


def _passageiros(passengers_data):
    """passengers_data: lista [{name}] (antigo) ou {"flightGroups": [[...]]} (CRM)."""
    if isinstance(passengers_data, dict):
        return [p for g in passengers_data.get("flightGroups") or [] if isinstance(g, list) for p in g]
    return passengers_data or []


def liberacoes(cpf_log, hoje):
    """cpf_usage_log (Volly) -> {conta_id: [{data, qtd}]} dos CPFs ativos, por data de volta.
    Ativo com data vencida (a Volly ainda nao virou pra liberado) volta hoje."""
    por_conta = {}
    for x in cpf_log:
        if x.get("status") != "ativo" or not x.get("release_date"):
            continue
        d = max(datetime.date.fromisoformat(x["release_date"][:10]), hoje)
        datas = por_conta.setdefault(x["account_id"], {})
        datas[d] = datas.get(d, 0) + 1
    return {c: [{"data": d.isoformat(), "qtd": q} for d, q in sorted(v.items())] for c, v in por_conta.items()}


def conta_de(contas, programa, lat):
    """Conta `programa` do mesmo titular da conta LATAM: por CPF, senao por nome."""
    do_programa = [c for c in contas if c.get("program") == programa]
    cpf = lat.get("holder_cpf")
    for c in do_programa:
        if cpf and c.get("holder_cpf") == cpf:
            return c
    nome = _nome(lat.get("name"))
    return next((c for c in do_programa if _nome(c.get("name")) == nome), None)


def montar(contas, transferencias, emissoes, hoje, lib):
    """Linhas da tabela `turbo`: uma por conta LATAM com clube (atual ou passado)
    ou com transferencia Livelo -> LATAM no periodo."""
    por_id = {c["id"]: c for c in contas}
    trans_por_conta, meses_por_conta = {}, {}
    for t in transferencias:
        if t.get("is_draft"):
            continue
        # so gasta o mes quem usou o bonus do clube (teto 9.1), de qualquer origem: veio com bonus,
        # ou caiu com o clube ja assinado. Transferencia sem clube nao conta.
        # shortcut: bonus de campanha sem clube tambem conta (a Volly nao separa); separar se atrasar assinatura
        dest = por_id.get(t.get("destination_account_id")) or {}
        desde = dest.get("club_member_since") if dest.get("club_active") else None
        if float(t.get("bonus_percentage") or 0) > 0 or (desde and t["transfer_date"][:10] >= desde[:10]):
            meses_por_conta.setdefault(t.get("destination_account_id"), set()).add(t["transfer_date"][:7])
        origem = por_id.get(t.get("source_account_id")) or {}
        if origem.get("program") != "Livelo":
            continue
        trans_por_conta.setdefault(t.get("destination_account_id"), []).append({
            "data": t["transfer_date"][:10],
            "pontos": t.get("source_total_points") or 0,
            "milhas": t.get("destination_miles") or 0,
            "bonus": t.get("bonus_percentage") or 0,
            "comprados": t.get("source_points_purchased") or 0,
            "valor_compra": float(t.get("source_purchase_amount") or 0),
            "cpm_livelo": t.get("source_cpm"),
            "cpm_latam": t.get("destination_cpm"),
        })

    emis_por_conta = {}
    for e in emissoes:
        emis_por_conta.setdefault(e.get("miles_account_id"), []).append(e)

    linhas = []
    for c in contas:
        if c.get("program") != "LATAM Pass":
            continue
        trans = sorted(trans_por_conta.get(c["id"], []), key=lambda t: t["data"], reverse=True)
        if not (c.get("club_active") or c.get("club_member_since") or trans or c.get("status") == "ativa"):
            continue
        liv = conta_de(contas, "Livelo", c) or {}
        linhas.append({
            "conta_id": c["id"],
            "titular": (c.get("name") or "").strip(),
            "status": c.get("status"),
            "clube_ativo": bool(c.get("club_active")),
            "custo_mensal": c.get("club_monthly_cost"),
            "milhas_mes": c.get("club_points_monthly"),
            "dia_venc": c.get("club_due_day"),
            "saldo_latam": c.get("balance") or 0,
            "cpm_latam": c.get("cpm"),
            "livelo_conta_id": liv.get("id"),
            "saldo_livelo": liv.get("balance") or 0,
            "cpm_livelo": liv.get("cpm"),
            "livelo_clube_ativo": bool(liv.get("club_active")),
            "livelo_custo_mensal": liv.get("club_monthly_cost"),
            "livelo_pontos_mes": liv.get("club_points_monthly"),
            "cpf_usados": c.get("cpf_used") or 0,
            "cpf_limite": c.get("cpf_limit") or LIMITE_CPF_PADRAO,
            "liberacoes": lib.get(c["id"], []),
            "transferencias": trans,
            "meses_transferidos": sorted(meses_por_conta.get(c["id"], ())),
            "membro_desde": c.get("club_member_since"),
            **uso(emis_por_conta.get(c["id"], []), hoje),
        })
    return linhas


def uso(emissoes, hoje):
    """Passageiros e milhas emitidos pela conta em 12 meses (e passageiros em 90 dias)."""
    corte90 = (hoje - datetime.timedelta(days=90)).isoformat()
    pax = milhas = pax90 = 0
    for e in emissoes:
        if e.get("refund_status"):
            continue
        n = len(_passageiros(e.get("passengers_data"))) or 1
        pax += n
        milhas += e.get("miles_quantity") or 0
        if e["emission_date"][:10] >= corte90:
            pax90 += n
    return {"pax_12m": pax, "milhas_12m": milhas, "pax_90d": pax90}


def _dia(ano, mes, dia):
    """Dia `dia` no mes, ou o ultimo dia se o mes for curto (4.4.1)."""
    ano, mes = ano + (mes - 1) // 12, (mes - 1) % 12 + 1
    return datetime.date(ano, mes, min(dia, calendar.monthrange(ano, mes)[1]))


def proxima_cobranca(dia_venc, hoje):
    d = _dia(hoje.year, hoje.month, dia_venc)
    return d if d >= hoje else _dia(hoje.year, hoje.month + 1, dia_venc)


def referencias(linhas, vendas):
    """Milhas por CPF de todas as vendas LATAM da agencia (12 meses, `uso` de todas as
    contas juntas) e CPM recente dos pontos Livelo."""
    pax, milhas = vendas["pax_12m"], vendas["milhas_12m"]
    cpms = sorted(float(t["cpm_livelo"]) for l in linhas for t in l.get("transferencias") or []
                  if t.get("cpm_livelo"))[-30:]
    return {"mi_por_cpf": round(milhas / pax) if pax and milhas else 37_000,
            "cpm_livelo": round(cpms[len(cpms) // 2], 2) if cpms else 28.0,
            # parametros do ciclo, pra tela mostrar o que a conta usou
            "lote": LOTE, "bonus": BONUS, "mensalidade": MENSALIDADE, "multa": MULTA,
            "milhas_ciclo": MILHAS_CICLO, "custo_ciclo": CUSTO_CICLO, "dia_assinar": DIA_ASSINAR,
            "horizonte_dias": HORIZONTE_DIAS}


def _mil(n):
    return f"{n:,}".replace(",", ".")


def _cpm_final(meses, l, ref):
    """CPM das milhas de um ciclo de `meses` transferencias: pontos + mensalidade + multa."""
    pontos = meses * LOTE
    proprios = min(pontos, l.get("saldo_livelo") or 0)
    # o que falta na Livelo sai pelo preco recente de compra, nao pelo CPM da conta
    custo = (proprios * float(l.get("cpm_livelo") or ref["cpm_livelo"]) + (pontos - proprios) * ref["cpm_livelo"]) / 1000
    return round((custo + CUSTO_CICLO) / ((meses * MILHAS_MES + MILHAS_CLUBE) / 1000), 2), pontos - proprios


def meses_que_cabem(sobra, mpc, extra=MILHAS_CLUBE):
    """Quantas transferencias de 130k os CPFs sobrando comportam (0 a 3)."""
    return next((n for n in range(MESES_CICLO, 0, -1) if sobra >= math.ceil((n * MILHAS_MES + extra) / mpc)), 0)


def analisar(l, ref, hoje):
    """Decide o proximo passo da conta. Devolve o dict gravado em turbo.analise."""
    mpc = ref["mi_por_cpf"]
    livres = max(0, (l.get("cpf_limite") or LIMITE_CPF_PADRAO) - (l.get("cpf_usados") or 0))
    limite_h = (hoje + datetime.timedelta(days=HORIZONTE_DIAS)).isoformat()
    voltam = sum(x["qtd"] for x in l.get("liberacoes") or [] if x["data"] <= limite_h)
    livres_h = livres + voltam
    cpf_estoque = math.ceil((l.get("saldo_latam") or 0) / mpc)
    cpf_ciclo = math.ceil(MILHAS_CICLO / mpc)
    sobra = livres_h - cpf_estoque
    ritmo = round((l.get("pax_90d") or 0) / 3, 1)  # CPFs por mes
    meses_estoque = round(cpf_estoque / ritmo, 1) if ritmo else None
    meses = meses_que_cabem(sobra, mpc) if livres > 0 else 0
    cpm_final, comprar = _cpm_final(meses or MESES_CICLO, l, ref)
    a = {"mi_por_cpf": mpc, "cpf_livres": livres, "cpf_livres_h": livres_h, "cpf_estoque": cpf_estoque,
         "cpf_ciclo": cpf_ciclo, "cpf_sobra": sobra, "ritmo": ritmo, "meses_estoque": meses_estoque,
         "meses": meses, "milhas_plano": (meses or MESES_CICLO) * MILHAS_MES + MILHAS_CLUBE,
         "pontos_comprar": comprar, "cpm_final": cpm_final, "tarefas": [], "avisos": [], "ref": ref}

    if l.get("clube_ativo"):
        return _etapa_clube(l, a, hoje)

    # assinar com bonus ja usado no mes (3o mes do ciclo anterior) estoura o teto de 30k: vai pro mes seguinte
    usado = hoje.isoformat()[:7] in (l.get("meses_transferidos") or ())
    janela = _dia(hoje.year, hoje.month, DIA_ASSINAR)
    if janela < hoje or usado:
        janela = _dia(hoje.year, hoje.month + 1, DIA_ASSINAR)
    if livres <= 0:
        a.update(acao="pausar", motivo="sem CPF livre agora")
    elif meses == 0:
        a.update(acao="pausar", motivo="estoque já ocupa os CPFs (sobram %d, 1 mês pede %d)"
                 % (sobra, math.ceil((MILHAS_MES + MILHAS_CLUBE) / mpc)))
    else:
        a.update(acao={3: "assinar", 2: "assinar_2meses", 1: "assinar_1mes"}[meses],
                 motivo="sobram %d CPFs depois do estoque; %d %s de transferência (o ciclo completo pede %d)"
                 % (sobra, meses, "mês" if meses == 1 else "meses", cpf_ciclo))
    if a["acao"] == "pausar":
        # quando as liberacoes futuras abrem espaco pro ciclo inteiro
        acum = livres - cpf_estoque
        for x in l.get("liberacoes") or []:
            acum += x["qtd"]
            if acum >= cpf_ciclo:
                a["volta_em"] = x["data"]
                break
        a.update(prazo=None, score=sobra)
        return a
    nomes = [MES_ABREV[(janela.month - 1 + k) % 12] for k in range(meses)]
    a.update(prazo=janela.isoformat(), score=meses * 1000 + sobra * 10 - cpm_final)
    a["tarefas"].append({"acao": a["acao"], "prazo": janela.isoformat(), "texto": "assinar o Clube Max e transferir %s em %s%s%s%s" % (
        _mil(LOTE), ", ".join(nomes[:-1]) + " e " + nomes[-1] if len(nomes) > 1 else nomes[0],
        ", pagando só 1 mensalidade" if meses == MESES_CICLO else " (os CPFs não comportam o ciclo de 3)",
        " — comprar %s pts Livelo" % _mil(comprar) if comprar else "",
        " — antes, quite a multa do ciclo anterior se ainda não quitou" if l.get("membro_desde") else "")})
    return a


def _etapa_clube(l, a, hoje):
    """Clube ativo: as 3 transferencias do ciclo, cancelar o cartao antes da 2a cobranca e o encerramento."""
    def tarefa(acao, prazo, texto):
        a["tarefas"].append({"acao": acao, "prazo": prazo.isoformat(), "texto": texto})

    dia = datetime.timedelta(days=1)
    feitos = set(l.get("meses_transferidos") or ())  # meses que ja usaram o bonus do clube
    desde = datetime.date.fromisoformat(l["membro_desde"][:10]) if l.get("membro_desde") else None
    venc = desde.day if desde else l.get("dia_venc")  # 4.4: a cobranca cai no dia da adesao
    a["score"] = 1000 + a["cpf_sobra"]
    if not venc:
        a.update(acao="aguardar", prazo=None, motivo="clube ativo, sem data de adesão nem vencimento na Volly")
        return a
    # sem data de adesao: assume que a proxima cobranca e a 2a
    cobra = _dia(desde.year, desde.month + 1, venc) if desde else proxima_cobranca(venc, hoje)
    ultimo = cobra + TOLERANCIA_DIAS * dia
    encerra = ultimo + dia
    if desde and l.get("dia_venc") and desde.day != l["dia_venc"]:
        a["avisos"].append("confira na Volly: membro desde %s mas vencimento dia %d (o prazo usa o dia da adesão)"
                           % (desde.strftime("%d/%m"), l["dia_venc"]))

    # (mes, prazo mostrado, ultimo dia, texto) de cada transferencia; o 3o mira o dia 1
    slots = []
    if desde:
        fim1 = _dia(desde.year, desde.month, 31)
        slots.append((desde, fim1, fim1, "1º mês: transferir %s pts Livelo → LATAM"))
    slots.append((cobra, cobra - dia, cobra - dia, "2º mês: transferir %s pts antes da cobrança de " + cobra.strftime("%d/%m")))
    m3 = _dia(cobra.year, cobra.month + 1, 1)
    if ultimo >= m3:
        slots.append((m3, m3, ultimo, "3º mês (sem pagar): transferir %s pts no dia 1 logo cedo, janela até "
                      + ultimo.strftime("%d/%m") + " — antes de comprar pontos, confira no app se o clube ainda aparece"))
    else:
        a["avisos"].append("cobrança no dia %d deixa a tolerância no mesmo mês da cobrança: sem 3º mês neste ciclo" % venc)
    if desde and desde.isoformat()[:7] in feitos and not any(
            t["data"] >= desde.isoformat() for t in l.get("transferencias") or [] if t["data"][:7] == desde.isoformat()[:7]):
        a["avisos"].append("o mês da adesão (%s) já teve transferência com bônus antes desta adesão: o 1º mês deste "
                           "ciclo fica sem bônus — não transfira de novo nele" % desde.strftime("%m/%Y"))
    pend = [s for s in slots if s[0].isoformat()[:7] not in feitos and s[2] >= hoje]
    falta = max(0, LOTE - (l.get("saldo_livelo") or 0))
    for k, (mes, prazo, _, texto) in enumerate(pend, 1):
        if a["cpf_sobra"] >= math.ceil(k * MILHAS_MES / a["mi_por_cpf"]):
            tarefa("transferir", prazo, texto % _mil(LOTE) + (" (faltam %s na Livelo)" % _mil(falta) if k == 1 and falta else ""))
        else:
            a["avisos"].append("CPFs não comportam a transferência de %s: pule" % mes.strftime("%m/%Y"))
    if cobra >= hoje:
        tarefa("cancelar", cobra - dia, "cancelar o CARTÃO (não o clube) antes da cobrança de %s e deixar só ele "
               "cadastrado: a cobrança falha e o 3º mês cai na tolerância" % cobra.strftime("%d/%m"))
    if encerra >= hoje:
        tarefa("encerrar", encerra, "o clube cancela sozinho por volta de %s: marque cancelado na Volly e quite a "
               "multa de R$ %s (sem ela não dá pra reassinar)" % (encerra.strftime("%d/%m"), f"{MULTA:.2f}".replace(".", ",")))
    else:
        a["avisos"].append("o ciclo terminou em %s e o clube segue ativo na Volly: confira se não está pagando "
                           "mensalidade cheia e marque cancelado" % encerra.strftime("%d/%m"))
    a["tarefas"].sort(key=lambda t: t["prazo"])
    n = (hoje.year - desde.year) * 12 + hoje.month - desde.month + 1 if desde else None
    a["acao"], a["prazo"] = (a["tarefas"][0]["acao"], a["tarefas"][0]["prazo"]) if a["tarefas"] else ("aguardar", None)
    a["motivo"] = ("clube ativo, %dº mês do ciclo de %d" % (n, MESES_CICLO) if n else "clube ativo") + (
        " — passou do ciclo, pode estar pagando mensalidade cheia" if encerra < hoje else "")
    return a


def aviso(linhas, hoje):
    """Texto HTML das tarefas com prazo perto, so as que ainda nao foram avisadas.
    Devolve (texto ou None, {conta_id: chave avisada})."""
    limite = (hoje + datetime.timedelta(days=AVISO_DIAS)).isoformat()
    itens, chaves = [], {}
    for l in linhas:
        for t in (l.get("analise") or {}).get("tarefas") or []:
            chave = "%s:%s" % (t["acao"], t["prazo"])
            if t["prazo"] <= limite and chave not in (l.get("avisado") or "").split("|"):
                itens.append((t["prazo"], l["titular"], t["texto"]))
                chaves.setdefault(l["conta_id"], []).append(chave)
    if not itens:
        return None, {}
    itens.sort()
    corpo = "\n".join("• <b>%s</b> até %s/%s — %s" % (tit, p[8:10], p[5:7], txt) for p, tit, txt in itens)
    return "<b>Clubes — próximos passos</b>\n%s" % corpo, chaves


PROGRAMAS_EMISSAO = ("LATAM Pass", "Smiles")


def montar_contas(contas, lib):
    """Linhas da tabela `contas_emissao`: toda conta LATAM Pass e Smiles, pra tela
    de sugestao de conta. Inclui as zeradas pra elas se atualizarem quando recebem saldo."""
    linhas = []
    for c in contas:
        programa = c.get("program")
        if programa not in PROGRAMAS_EMISSAO:
            continue
        usados = c.get("cpf_used") or 0
        linhas.append({
            "conta_id": c["id"],
            "titular": (c.get("name") or "").strip(),
            "programa": programa,
            "saldo": c.get("balance") or 0,
            "cpm": c.get("cpm"),
            "clube_ativo": bool(c.get("club_active")),
            "cpf_usados": usados,
            "cpf_limite": c.get("cpf_limit") or LIMITE_CPF_PADRAO,
            "liberacoes": lib.get(c["id"], []),
        })
    return linhas


def sincronizar(volly, supabase_url, service_key, telegram_token=None, telegram_chat=None,
                plano=False, hoje=None):
    """Le a Volly, analisa cada conta, regrava a tabela `turbo` e avisa no Telegram."""
    import clubes_regras  # importa este modulo: aqui dentro pra nao virar ciclo
    hoje = hoje or datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=-3))).date()
    inicio = (hoje - datetime.timedelta(days=366)).isoformat()
    contas = volly.milhas_contas()
    transferencias = volly.milhas_transferencias(inicio)
    emissoes = volly.emissoes_passageiros(inicio)
    lib = liberacoes(volly.cpf_usage_log(), hoje)
    linhas = montar(contas, transferencias, emissoes, hoje, lib)
    latam = {c["id"] for c in contas if c.get("program") == "LATAM Pass"}
    ref = referencias(linhas, uso([e for e in emissoes if e.get("miles_account_id") in latam], hoje))
    agora = datetime.datetime.now(datetime.timezone.utc).isoformat()
    antigas = {} if plano else {a["conta_id"]: a for a in supabase_rest.select(
        supabase_url, service_key, "turbo", {"select": "conta_id,avisado", "limit": 5000})}
    # runway: quantos meses os CPFs LATAM da agencia ainda aguentam no ritmo atual
    ritmo = sum(l["pax_90d"] for l in linhas) / 3
    limite = (hoje + datetime.timedelta(days=HORIZONTE_DIAS)).isoformat()
    cpfs = sum(max(0, l["cpf_limite"] - l["cpf_usados"]) +
               sum(x["qtd"] for x in l["liberacoes"] if x["data"] <= limite) for l in linhas)
    ref["cpf_dura_meses"] = round(cpfs / ritmo, 1) if ritmo else None
    for l in linhas:
        l["atualizado_em"] = agora
        l["analise"] = analisar(l, ref, hoje)
        del l["meses_transferidos"]  # so a analise usa; a tabela nao tem a coluna
        l["avisado"] = (antigas.get(l["conta_id"]) or {}).get("avisado")  # upsert nao zera o aviso
    clubes = clubes_regras.decidir(linhas, contas, emissoes, volly.milhas_bonus_futuros(hoje.isoformat()), ref, hoje)
    contas_emissao = montar_contas(contas, lib)
    for l in contas_emissao:
        l["atualizado_em"] = agora
    if not plano and linhas:
        supabase_rest.upsert(supabase_url, service_key, "turbo", linhas, "conta_id")
    if not plano and contas_emissao:
        supabase_rest.upsert(supabase_url, service_key, "contas_emissao", contas_emissao, "conta_id")
    texto, chaves = aviso(linhas, hoje)
    if texto and not plano:
        ok, _ = alertas.enviar_telegram(telegram_token, telegram_chat, texto)
        if ok:
            for l in linhas:
                if l["conta_id"] in chaves:
                    # guarda so as chaves de prazo ainda aberto pra coluna nao crescer
                    vivas = [c for c in (l.get("avisado") or "").split("|") if c and c[-10:] >= hoje.isoformat()]
                    supabase_rest.atualizar(supabase_url, service_key, "turbo", {"conta_id": "eq." + l["conta_id"]},
                                            {"avisado": "|".join(vivas + chaves[l["conta_id"]])})
    return {"titulares": len(linhas), "com_clube": sum(l["clube_ativo"] for l in linhas),
            "contas_emissao": len(contas_emissao), "avisos": len(chaves) if texto else 0,
            "assinar": sum(l["analise"]["acao"] == "assinar" for l in linhas),
            "pausar": sum(l["analise"]["acao"] == "pausar" for l in linhas),
            "clubes_cancelar": clubes["cancelar"], "economia_mes": clubes["economia_mes"]}
