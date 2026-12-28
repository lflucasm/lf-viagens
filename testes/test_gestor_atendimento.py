"""Teste rapido do gestor de atendimento (dados sinteticos). Uso: python3 testes/test_gestor_atendimento.py"""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import gestor_atendimento as g

# telefone casa com e sem DDI e com e sem o 9
assert g._fone("+55 (84) 99876-5432") == g._fone("84 9876-5432") == "98765432"
assert g._fone("123") == ""

nomes = {"u-carla": "Carla"}
m = lambda d, corpo, autor=None, nota=False, t="2026-12-01T10:00:00+00:00": {
    "direction": d, "body": corpo, "author_user_id": autor, "is_internal_note": nota, "created_at": t}
assert g._papel(m("in", "oi"), nomes) == "CLIENTE"
assert g._papel(m("out", "*Luna*\nOi"), nomes) == "LUNA"
assert g._papel(m("out", "oi", "u-carla"), nomes) == "EQUIPE(Carla)"
assert g._papel(m("out", "oi"), nomes) == "EQUIPE(celular)"
assert g._papel(m("out", "msg da coluna", "u-robo"), nomes) == "AUTOMACAO"
assert g._papel(m("out", "nota", nota=True), nomes) == "NOTA"

# tempo de resposta: automacao nao conta como resposta, Carla respondeu 30 min depois
conv = {"c": [m("in", "oi", t="2026-12-01T10:00:00+00:00"),
              m("out", "auto", "u-robo", t="2026-12-01T10:01:00+00:00"),
              m("out", "ola", "u-carla", t="2026-12-01T10:30:00+00:00")]}
t = g.metricas_time(conv, nomes)
assert t["EQUIPE(Carla)"] == {"msgs_enviadas": 1, "respostas": 1, "resposta_media_min": 30} and "AUTOMACAO" not in t

# espera dispensada: encerrada depois da ultima msg do cliente, ou retorno agendado (cliente/atendente pediu)
agora = dt.datetime(2026, 12, 11, 16, 0, tzinfo=dt.timezone.utc)
ult = dt.datetime(2026, 12, 11, 15, 19, tzinfo=dt.timezone.utc)
assert g.dispensa_espera(ult, ult + dt.timedelta(minutes=36), None, agora) == "encerrada"
assert g.dispensa_espera(ult, ult - dt.timedelta(hours=1), None, agora) is None  # cliente escreveu de novo depois
assert g.dispensa_espera(ult, None, None, agora) is None
jan = {"next_contact_at": "2027-01-10T12:00:00+00:00", "next_contact_asked_by_customer": True, "last_reason": ""}
assert g.dispensa_espera(ult, None, jan, agora) == "luna"
assert g.dispensa_espera(ult, None, dict(jan, next_contact_asked_by_customer=False, last_reason="atendente agendou"), agora) == "luna"
assert g.dispensa_espera(ult, None, dict(jan, next_contact_asked_by_customer=False), agora) is None  # Luna decidiu: pergunta segue aberta
assert g.dispensa_espera(ult, None, dict(jan, next_contact_at="2026-12-10T12:00:00+00:00"), agora) is None  # data ja passou

# situacao: ganho em qualquer funil = fechou; so perdidos = perdeu
funis = {"fc": "Funil Comercial", "rv": "Recuperação de Venda", "pv": "Pós-Venda"}
pl = [{"funnel_id": "fc", "quote_id": "aaaaaaaa-1", "column_key": "perdido"},
      {"funnel_id": "rv", "quote_id": "aaaaaaaa-1", "column_key": "recuperado"},
      {"funnel_id": "fc", "quote_id": "bbbbbbbb-1", "column_key": "perdido"},
      {"funnel_id": "rv", "quote_id": "bbbbbbbb-1", "column_key": "perdido_recente"},
      {"funnel_id": "fc", "quote_id": "cccccccc-1", "column_key": "proposta"},
      {"funnel_id": "pv", "quote_id": "dddddddd-1", "column_key": "concluido"}]
sit = g.situacao_dos_cards(pl, funis)
assert sit == {"aaaaaaaa": "fechou", "bbbbbbbb": "perdeu", "cccccccc": "aberto (proposta)"}
assert g.situacao_dos_cards(pl, funis, ["proposta"])["cccccccc"] == "fechou"  # coluna Fechado = pago e bilhete enviado
assert "Fechado" in g.COLUNAS_ENCERRADAS and "Fechado" in g.ETAPAS_CRM and "Aprovado" not in g.ETAPAS_CRM  # Aprovado e so do dono

# previsoes: vale a ultima de cada card; placar por faixa de chance
linhas = [{"criado_em": "2026-12-01T11:00:00+00:00", "previsoes": [
              {"quote_id": "aaaaaaaa", "cliente": "Ana", "chance_pct": 50, "motivo": "x"}]},
          {"criado_em": "2026-12-02T11:00:00+00:00", "previsoes": [
              {"quote_id": "aaaaaaaa", "cliente": "Ana", "chance_pct": 80, "motivo": "y"},
              {"quote_id": "bbbbbbbb", "cliente": "Bia", "chance_pct": 75, "motivo": "z"},
              {"quote_id": "cccccccc", "cliente": "Caio", "chance_pct": 40, "motivo": "w"}]}]
r = g.conferir_previsoes(linhas, sit)
assert r["placar"]["chance_70_ou_mais"] == {"n": 2, "fecharam": 1, "perderam": 1}
assert r["placar"]["chance_abaixo_70"] == {"n": 1, "fecharam": 0, "perderam": 0}

# saida da IA: topo obrigatorio
topo, rod, its, apr = g.validar({"topo": " oi ", "rodape": "", "itens": [{"id": "x"}], "aprendizados": ""})
assert topo == "oi" and rod == "" and its == [{"id": "x"}] and apr == ""
try:
    g.validar({"topo": "  ", "itens": [], "rodape": "", "aprendizados": ""})
    raise AssertionError("mensagem vazia deveria falhar")
except ValueError:
    pass

# follow-up da Luna: quem agendou, tentativa e horario de Brasilia
f = g.followup_da_luna({"attempts": 2, "next_contact_at": "2026-12-03T12:00:00+00:00",
                        "next_contact_asked_by_customer": False, "last_reason": "Retoma a cotacao"}, 6)
assert f == {"proximo_contato": "03/12 09:00", "tentativa": "3 de 6", "quem_agendou": "Luna decidiu",
             "motivo": "Retoma a cotacao"}
assert g.followup_da_luna({"next_contact_asked_by_customer": True, "last_reason": "Cliente pediu contato"},
                          None)["quem_agendou"] == "cliente pediu"
assert g.followup_da_luna({"next_contact_asked_by_customer": True,
                           "last_reason": "agendado por um atendente para sex."}, 6)["quem_agendou"] == "atendente agendou"

# equilibrio: so move parado (follow-up/monitoramento), o mais antigo primeiro, ate diferenca de 1; dono fora do pool
def _c(i, dono, col, dias, fu=None):
    return {"id": i, "responsavel": dono, "coluna": col, "dias_na_coluna": dias, "followup": fu}
cs = {i: _c(i, "A", "Follow-up · Sem resposta", d) for i, d in enumerate((1, 9, 5, 3))}
cs["p"] = _c("p", "A", "Proposta Enviada", 99)           # nao se move
cs["d"] = _c("d", "Dono", "Follow-up · Sem resposta", 50)                  # dono nao esta no pool: fica
cs["z"] = _c("z", "B", "Monitoramento", 2)
mov = g.equilibrar(cs, ["A", "B"])
assert mov == [{"de": "A", "para": "B", "qtd": 2}], mov
assert cs[1]["puxar_por"] == cs[2]["puxar_por"] == "B" and cs[1]["responsavel"] == "A"   # sugere: responsavel nao muda
assert "puxar_por" not in cs[0] and "puxar_por" not in cs["p"] and "puxar_por" not in cs["d"]  # os de 9 e 5 dias saem; proposta e dono ficam
assert g.equilibrar(cs, []) == [] and g.equilibrar(cs, ["A"]) == []

# responsavel do CRM com outra grafia ("yasmim ..." x "Yasmin") nao vira "Sem dono"; ex-equipe e o dono, sim
g.ATENDENTES, g.EX_EQUIPE = ["Bruno", "Yasmin"], {"caio"}
assert g._responsavel("yasmim sobrenome teste") == g._responsavel("YASMIN") == "Yasmin"
assert g._responsavel("Bruno da Cunha Moura") == "Bruno"
assert g._responsavel("Caio Fernando") is None and g._responsavel("Lucas Fellype") is None and g._responsavel(None) is None

# checagem 13h/17h: so passa do limite, por dono, sem card vira quem falou por ultimo; vazio = None
g.ATENDENTES = ["Ana", "Carla"]
cs = {"1": {"id": "c1", "cliente": "Zé", "coluna": "Aguardando Atendimento", "horas_na_coluna": 5, "titulo": "NAT > SP", "responsavel": "Ana"},
      "2": {"id": "c2", "cliente": "Li", "coluna": "Aguardando Atendimento", "horas_na_coluna": 1, "titulo": "X", "responsavel": "Ana"},
      "3": {"id": "c3", "cliente": "Velho", "coluna": "Aguardando Atendimento", "horas_na_coluna": 300, "titulo": "Y", "responsavel": "Ana"}}
es = [{"contato": "Bia Souza", "card": None, "horas_esperando": 4, "ultimo_do_time": "EQUIPE(Carla)"},
      {"contato": "Rui", "card": None, "horas_esperando": 6, "ultimo_do_time": "EQUIPE(celular)"},
      {"contato": "Edu", "card": None, "horas_esperando": 2, "ultimo_do_time": None}]
ms = g.checagem(cs, es)
m = "\n\n".join(ms)
assert len(ms) == 1 and ms[0].startswith("⏰ *Checagem 13h*") and "⏳ *Pendências agora*: 2 esperando resposta · 1 cotação nova parada" in ms[0]
assert "*Zé* · NAT > SP\n   → Responder agora (cotação nova parada há 5h)" in m
assert "Li" not in m and "Velho" not in m and "Edu" not in m                       # novo demais, velho demais, espera curta
assert "@Carla · 1 pendência\n\n🔴 *Responder agora*\n1. *Bia Souza* · sem card no CRM" in m                 # nome completo, dono = quem falou por ultimo
assert g._completo("  Ana   Paula Souza ") == "Ana Paula Souza" and g._completo(None) == "?"
# sem responsavel: bloco "Sem dono" marca os atendentes para alguem pegar
assert "🙋 *Sem dono* · @Ana @Carla, quem assumir responde" in m and "   → Assumir e responder (cliente esperando há 6h)" in m
assert g.checagem({}, []) is None
# dono do negocio nao e atendente -> Sem dono; espera acima de 48h fica para o briefing; mesmo cliente 1 vez
m2 = "\n".join(g.checagem({"9": {"id": "c9", "cliente": "Nina", "coluna": "Follow-up · Sem resposta", "titulo": "T", "responsavel": "Lucas"}},
                          [{"contato": "Nina", "card": "c9", "horas_esperando": 10, "ultimo_do_time": "EQUIPE(Lucas)"},
                           {"contato": "Velha", "card": None, "horas_esperando": 70, "ultimo_do_time": None}]))
assert "@Lucas" not in m2 and "*Sem dono*" in m2 and "Velha" not in m2
m3 = "\n".join(g.checagem({"1": cs["1"], "5": {"id": "c5", "cliente": "Zé", "coluna": "Aguardando Atendimento", "horas_na_coluna": 9, "titulo": "Outro", "responsavel": "Ana"}}, []))
assert m3.count("*Zé*") == 1 and "há 9h" in m3
# 17h: quentes da manha (previsao >= 60% de hoje, card ainda aberto) entram mesmo sem ninguem esperando
agora = dt.datetime(2026, 12, 8, 17, 0, tzinfo=g.BRT)
hist = [{"criado_em": "2026-12-08T11:00:00+00:00", "turno": "manha", "previsoes": [
            {"quote_id": "c1", "chance_pct": 74}, {"quote_id": "c2", "chance_pct": 50}, {"quote_id": "fechado", "chance_pct": 90}]},
        {"criado_em": "2026-12-07T11:00:00+00:00", "turno": "manha", "previsoes": [{"quote_id": "c3", "chance_pct": 80}]}]
q = g.quentes_da_manha(hist, cs, agora)
assert [(x["cliente"], x["chance"], x["dono"], x["parado"]) for x in q] == [("Zé", 74, "Ana", True)], q
mt = g.checagem({}, [], (), "tarde", q, agora)
assert mt[0].startswith("⏳ *Checagem 17h* · ter 08/12") and "1 quente da manhã sem avanço" in mt[0] and "Luna só vai até 19h30" in mt[0]
assert ("@Ana · 1 pendência\n\n🔥 *Quentes da manhã sem avanço* · último toque hoje\n1. *Zé* · NAT > SP · 74%\n"
        "   → Fechar ou marcar o próximo passo com data") in mt[0], mt[0]
# 13h completo: placar desde o bom dia, valor, acao da manha, o que andou, em jogo, quem esta em dia
hist[0]["previsoes"][0].update(acao="enviar a proposta revisada", motivo="pediu desconto")
cs2 = dict(cs, a={"id": "ca", "cliente": "Lu", "coluna": "Proposta Enviada", "horas_na_coluna": 2, "titulo": "Z", "responsavel": "Carla"})
cs2["1"] = dict(cs["1"], valor=3600)
mov = {"aprovados": [{"cliente": "Mo", "valor": 8000, "responsavel": "Ana"}], "cards_novos": [{}, {}], "perdidos": []}
mc = g.checagem(cs2, [], (), "meio", g.quentes_da_manha(hist, cs2, agora), agora, mov, {"Ana": 20000}, (), 6)
assert "📊 *Desde o bom dia*: 1 aprovado (R$ 8 mil) · 2 cards novos · 1 andou de etapa" in mc[0], mc[0]
ana = mc[0]
assert "@Ana · 2 pendências · R$ 20 mil em jogo" in ana and "1. *Zé* · NAT > SP · R$ 3,6 mil" in ana
assert "   → Enviar a proposta revisada (pediu desconto)" in ana and "✅ *Andou desde o bom dia*: Mo (aprovado)" in ana
assert "✅ *Sem pendência*: @Carla (andou: Lu (Proposta Enviada))" in ana and "@Carla ·" not in ana
# quente que andou de coluna desde a manha nao e cobrado
assert not g.quentes_da_manha(hist, dict(cs, **{"1": dict(cs["1"], coluna="Proposta Enviada", horas_na_coluna=1)}), agora)[0]["parado"]
assert g.quentes_da_manha([], cs, agora) == []

# dinheiro primeiro: Emissao sempre, Negociacao/Proposta parada 1 dia+, follow-up vencido; retorno combinado, recuperacao e
# card novo ficam de fora; sem responsavel vai para o "Sem dono" (marca todos); monitoramento e do time todo; pode repetir
c = lambda i, cli, col, **k: dict({"id": i, "cliente": cli, "coluna": col, "funil": "Funil Comercial", "titulo": "T" + i, "valor": 1000,
                                  "responsavel": "Ana", "dias_na_coluna": 3, "horas_na_coluna": 72}, **k)
cs3 = {"f": c("f", "Paulo", "Emissão", valor=12000, responsavel=None, dias_na_coluna=0, horas_na_coluna=20),
       "n": c("n", "Marta", "Negociação", valor=38000, followup="atrasado desde 2026-12-09"),
       "p": c("p", "Lia", "Proposta Enviada", valor=9000, responsavel="Carla"),
       "p0": c("p0", "Novo", "Proposta Enviada", dias_na_coluna=0, horas_na_coluna=5),                       # proposta de hoje: Luna toca
       "j": c("j", "Jan", "Negociação", followup_da_luna={"quem_agendou": "cliente pediu", "proximo_contato": "10/01 09:00"}),
       "r": c("r", "Rec", "Negociação", funil="Recuperação de Venda"),
       "m": c("m", "Mon", "Monitoramento"),
       "e": c("e", "Esp", "Negociação", valor=5000)}
assert [x["id"] for x in g.vender_hoje(cs3)] == ["f", "n", "e", "p"]       # fechamento, depois negociacao por valor, proposta
agora = dt.datetime(2026, 12, 11, 13, 0, tzinfo=g.BRT)
mon = [{"cliente": "Zeus", "dias": None, "avaliado": False}, {"cliente": "Juarez", "dias": 19, "avaliado": True},
       {"cliente": "Diego", "dias": 7, "avaliado": True}]
r = g.checagem(cs3, [{"contato": "Esp", "card": "e", "horas_esperando": 5, "ultimo_do_time": "EQUIPE(Ana)"}], (), "meio", (), agora,
               None, {}, mon, None, [{"proximo_contato": "11/12 15:00"}, {"proximo_contato": "11/12 12:00"}, {"proximo_contato": "12/12 09:00"}])
t = r[0]
assert "💰 *Em jogo*: R$ 67 mil em aberto no funil · R$ 64 mil para vender hoje" in t, t
assert "Jan" not in t and "Rec" not in t and "Novo" not in t and "Mon (" not in t
assert "🤖 *Luna* ainda faz 1 follow-up hoje" in t                                                  # so o das 15h: o das 12h passou, o de amanha nao
assert t.count("*Esp*") == 2                                             # esperando resposta e tambem para vender hoje
assert ("🙋 *Sem dono* · @Ana @Carla, quem assumir responde · 1 pendência\n\n💰 *Onde dá para vender hoje*\n"
        "1. *Paulo* · Tf · R$ 12 mil\n   → Fechar hoje: pagamento, dados dos passageiros e bilhete (Emissão há 20h)") in t, t
assert "→ Tratar a objeção e combinar a data de retorno (Negociação há 3 dias · follow-up atrasado)" in t
assert "→ Confirmar que recebeu e perguntar se atende (Proposta Enviada há 3 dias)" in t
# monitoramento: uma linha para o time todo, na abertura, do mais atrasado para o menos
assert ("🔭 *Monitoramento · todo o time* (3): avaliar hoje o voo e o preço de Zeus (nunca avaliado), Juarez (há 19 dias), "
        "Diego (há 7 dias). Ao avaliar, concluir a tarefa na Volly.") in t and t.count("🔭") == 1

# pos-venda: tipos pelas etiquetas, proximo embarque, bloco em codigo, insercao antes do "Sem dono"
assert g.tipos_pos_venda(["Urgente", "PV Check-in", "alteração de voo"]) == ["Remarcação", "Check-in"]
assert g.tipos_pos_venda(["Pós-venda"]) == ["Outro"] and g.tipos_pos_venda(["Urgente", "Lead novo"]) == []
agora = dt.datetime(2026, 12, 6, 12, 0, tzinfo=g.BRT)
voo = {"outbound": [{"date": "2026-12-08T15:00:00.000Z", "time": "21:30", "airline": "Gol", "locator": "ABC123"}],
       "return": [{"date": "2026-12-20T15:00:00.000Z", "time": "10:00", "airline": "Gol", "locator": "ABC123"}]}
prox, ultima, cia, loc = g.proximo_embarque(voo, agora)
assert prox == dt.datetime(2026, 12, 8, 21, 30, tzinfo=g.BRT) and ultima.day == 20 and (cia, loc) == ("Gol", "ABC123")
assert g.proximo_embarque({}, agora) == (None, None, None, None) and g.proximo_embarque(None, agora)[0] is None
cards_pv = [{"cliente": "Ivo", "titulo": "NAT > SP", "embarque": "08/12 21:30", "dias_para_embarque": 1.4, "viajando": False,
             "companhia": "Gol", "localizador": "ABC123"},
            {"cliente": "Eva", "titulo": "REC > LIS", "embarque": "12/12 09:00", "dias_para_embarque": 5.9, "viajando": False,
             "companhia": "TAP", "localizador": "ZZZ999"},
            {"cliente": "Gil", "titulo": "X", "embarque": None, "dias_para_embarque": None, "viajando": True}]
conv_pv = [{"contato": "Rita", "tipos": ["Reembolso"], "card": "SP > MIA", "embarque_em_dias": 40, "horas_esperando": 5.2},
           {"contato": "Leo", "tipos": ["Sem etiqueta"], "card": "NAT > SP", "embarque_em_dias": 1.4, "horas_esperando": None}]
b = g.bloco_pos_venda(cards_pv, conv_pv)
assert b.startswith("🛎️ *Pós-venda*") and "1. *Rita* · SP > MIA · Reembolso · esperando há 5h\n   → Abrir o pedido" in b
assert "etiqueta PV" in b and "embarca amanhã" in b
assert b.index("Rita") < b.index("Leo")
# embarque/check-in/viajando ficam no CRM: so entram clientes pedindo algo
assert "Embarque em" not in b and "Viajando" not in b and "Gil" not in b and "Eva" not in b and "ABC123" not in b
assert g.bloco_pos_venda(cards_pv, []) == "" and g.bloco_pos_venda([], []) == ""
# meio: so pos-venda esperando >= 2h; pos-venda sozinho ja gera mensagem
m4 = "\n".join(g.checagem({}, [], conv_pv + [{"contato": "Zed", "tipos": ["Check-in"], "card": "T", "embarque_em_dias": 1, "horas_esperando": 1}]))
assert "*Rita*" in m4 and "Zed" not in m4 and "Leo" not in m4
# pos-venda pelo tom da conversa (a etiqueta e so dica): reembolso + cotacao de hotel na mesma conversa = nos 2 blocos;
# etiqueta velha sem pedido aberto = fora do pos-venda; conversa sem etiqueta pedindo check-in = pos-venda
_pv = lambda nome, tipos, h=None: {"contato": nome, "tipos": tipos, "card": None, "embarque_em_dias": None, "horas_esperando": h}
cv = [{"id": "conv-a", "contato": "Leandro", "horas_esperando": 20, "dono": None, "pos_venda_dica": _pv("Leandro", ["Reembolso", "Bagagem"], 20)},
      {"id": "conv-b", "contato": "Velha", "horas_esperando": 3, "dono": None, "pos_venda_dica": _pv("Velha", ["Check-in"], 3)},
      {"id": "conv-c", "contato": "Sem etiqueta", "horas_esperando": 6, "dono": None, "pos_venda_dica": None},
      {"id": "conv-d", "contato": "Esquecida", "horas_esperando": 2, "dono": None, "pos_venda_dica": _pv("Esquecida", ["Assento"], 2)}]
its_pv = g.itens_da_fila({}, cv)
ia_pv = [{"id": "conv-a", "assunto": "Hotel", "acao": "cotar hotel", "motivo": "pediu cotação", "secao": "novas", "chance_pct": None,
          "prioridade": 50, "pos_venda": True, "tipos_pos_venda": ["Reembolso"]},
         {"id": "conv-b", "assunto": "", "acao": "", "motivo": "", "secao": "ignorar", "chance_pct": None, "prioridade": 0,
          "pos_venda": False, "tipos_pos_venda": []},
         {"id": "conv-c", "assunto": "", "acao": "", "motivo": "", "secao": "ignorar", "chance_pct": None, "prioridade": 0,
          "pos_venda": True, "tipos_pos_venda": ["Check-in"]}]
conv_ia = g.pos_venda_da_ia(its_pv, ia_pv, [cv[0]["pos_venda_dica"], cv[1]["pos_venda_dica"], cv[3]["pos_venda_dica"]])
assert [(c["contato"], c["tipos"]) for c in conv_ia] == [("Leandro", ["Reembolso"]), ("Sem etiqueta", ["Check-in"]), ("Esquecida", ["Assento"])]
assert conv_ia[0]["horas_esperando"] == 20 and conv_ia[1]["horas_esperando"] == 6        # horas da conversa, mesmo sem dica
venda = {i["id"] for i in g.aplicar_ia(its_pv, ia_pv)}
assert "conv-a" in venda and "conv-b" not in venda and "conv-c" not in venda               # Leandro segue na venda tambem
# perda definitiva (desistiu/comprou fora) nao vira follow-up; preco e "nao respondeu" continuam
assert all(g.perda_definitiva(m) for m in ("Desistiu da viagem", "Comprou direto com a companhia", "Comprou com concorrente", "Usou milhas proprias"))
assert not any(g.perda_definitiva(m) for m in (None, "Preço acima do orçamento", "Não respondeu mais", "Aguardando resposta de terceiros"))
assert g.perda_definitiva("Não respondeu mais", "cliente disse que desistiu") and not g.perda_definitiva(None, None)
# copia de teste (so_whatsapp): sem OpenWA configurado nunca cai no Telegram (a nuvem ja manda la)
_antes = {k: os.environ.pop(k, None) for k in ("OPENWA_URL", "OPENWA_SESSION_ID", "OPENWA_API_KEY", "WHATSAPP_GRUPO_TIME")}
canal, erro = g.entregar(["x"], so_whatsapp=True)
assert canal is None and "OpenWA" in erro
os.environ.update({k: v for k, v in _antes.items() if v is not None})

# OpenWA: conexao nem abriu -> tenta pelo painel (16/12/2026: maquinas do Actions que nao conectam na VPS)
import socket
import urllib.error
import urllib.request as _ur
_urlopen, _sleep, _esperas, _alvos = _ur.urlopen, g.time.sleep, [], []
_req = _ur.Request("https://openwa.test/send", data=b"{}", headers={"x-api-key": "k"})
g.time.sleep = _esperas.append
class _Resp:
    def read(self): return b"ok"
def _simula(*falhas):
    fila, g._wa_pelo_painel = list(falhas), False
    _alvos.clear()
    def _u(req, timeout=None):
        _alvos.append(req)
        e = fila.pop(0) if fila else None
        if e: raise e
        return _Resp()
    _ur.urlopen = _u
    return fila
try:
    sem_conexao = lambda: urllib.error.URLError(socket.timeout("timed out"))
    _simula(sem_conexao()); _esperas.clear()
    assert g._enviar_openwa(_req, "s1") == b"ok" and not _esperas         # 2a ja vai pelo painel, sem esperar
    assert [a.full_url for a in _alvos] == ["https://openwa.test/send", g.WA_PAINEL]
    assert _alvos[1].get_header("X-api-key") == "k" and _alvos[1].get_header("X-openwa-session") == "s1" and _alvos[1].data == b"{}"
    g._enviar_openwa(_req, "s1")
    assert _alvos[-1].full_url == g.WA_PAINEL                             # proxima mensagem da rodada: direto pelo painel
    _simula(sem_conexao(), sem_conexao(), sem_conexao()); _esperas.clear()
    try: g._enviar_openwa(_req, "s1"); assert False
    except urllib.error.URLError: assert len(_esperas) == 1               # esgotou: sobe (entregar cai no Telegram)
    for fatal in (urllib.error.HTTPError("u", 401, "no", {}, None), socket.timeout("The read operation timed out")):
        fila = _simula(fatal, None); _esperas.clear()
        try: g._enviar_openwa(_req, "s1"); assert False
        except (urllib.error.HTTPError, socket.timeout): assert not _esperas and fila == [None]  # sem repetir
finally:
    _ur.urlopen, g.time.sleep, g._wa_pelo_painel = _urlopen, _sleep, False

# fila por pessoa e secao: ninguem some, cada cliente 1 vez, 3 por secao + "Na fila" da propria secao
g.ATENDENTES, g.EX_EQUIPE = ["Ana", "Bia"], set()
def _k(i, cli, col, dono, dias=1, **kw):
    return dict({"id": i, "cliente": cli, "client_id": cli, "titulo": "T" + i, "coluna": col, "responsavel": dono,
                 "dias_na_coluna": dias, "valor": 1000 * int(i[1:]), "followup": None}, **kw)
cs = {k: c for k, c in ((c["id"], c) for c in [
    _k("c1", "Ana1", "Emissão", "Ana"), _k("c2", "Ze", "Follow-up · Sem resposta", "Ana", 9), _k("c3", "Ze", "Monitoramento", "Ana", 2),
    _k("c4", "Lu", "Follow-up · Sem resposta", "Ana"), _k("c5", "Mo", "Follow-up · Sem resposta", "Ana"), _k("c6", "Ni", "Follow-up · Sem resposta", "Ana"),
    _k("c7", "Ot", "Proposta Enviada", "Ana"), _k("c8", "Pa", "Monitoramento", "Ana", 30, puxar_por="Bia"),
    _k("c9", "Qu", "Aguardando Atendimento", None), _k("c10", "Ra", "Não fechou", None, followup="agendado 2099-01-01"),
    _k("c11", "Sa", "Monitoramento", "Ana", esperando_h=5)])}
g.unir_por_cliente(cs)
assert "c3" not in cs and cs["c2"]["cards_do_cliente"] == 2                       # Ze: fica o follow-up, 1 vez so
its = g.itens_da_fila(cs, [{"id": "conv-1", "contato": "tia", "horas_esperando": 4, "dono": None},
                           {"id": "conv-2", "contato": "Fornecedor", "dono": None}])
assert "c10" not in {i["id"] for i in its}                                        # perdido recente agendado: em dia
ia = [{"id": "c7", "assunto": "NAT → SP", "acao": "ligar e fechar o pagamento.", "motivo": "pediu para emitir",
       "secao": "fechar", "chance_pct": 85, "prioridade": 90},
      {"id": "c2", "assunto": "x", "acao": "y", "motivo": "z", "secao": "ignorar", "chance_pct": None, "prioridade": 1},
      {"id": "c4", "assunto": "a", "acao": "b", "motivo": "sem resposta há 9 dias", "secao": "novas", "chance_pct": None,
       "prioridade": 50, "etapa_certa": "Follow-up · Sem resposta"},
      {"id": "c5", "assunto": "a", "acao": "b", "motivo": "cliente aprovou", "secao": "fechar", "chance_pct": None,
       "prioridade": 60, "etapa_certa": "Emissão", "motivo_etapa": "aprovou e mandou dados em 09/12"},
      {"id": "c6", "assunto": "a", "acao": "b", "motivo": "c", "secao": "followups", "chance_pct": None,
       "prioridade": 10, "etapa_certa": "inventada"},
      {"id": "conv-2", "assunto": "", "acao": "", "motivo": "", "secao": "ignorar", "chance_pct": None, "prioridade": 0}]
its = g.aplicar_ia(its, ia)
sec = {i["id"]: i["secao"] for i in its}
assert sec["c7"] == "fechar" and sec["c2"] == "demais" and sec["c4"] == "followups"  # card nao e ignorado; coluna manda
assert sec["c8"] == "puxar" and sec["c11"] == "negociacao" and "conv-2" not in sec and sec["conv-1"] == "novas"  # esperando = negociacao
# ordem: fechar > negociacao/proposta > cotacao nova > follow-up frio > monitoramento; proposta fria (>5 dias) vira follow-up
assert g.SECOES[:5] == ("fechar", "negociacao", "novas", "followups", "monitoramento")
assert [g.secao_do_card(_k("c%d" % i, "X", col, "Ana", d, **kw)) for i, (col, d, kw) in enumerate([
    ("Emissão", 1, {}), ("Negociação", 30, {}), ("Proposta Enviada", 3, {}), ("Proposta Enviada", 9, {}),
    ("Proposta Enviada", 9, {"esperando_h": 4}), ("Em Cotação", 1, {}), ("Em Cotação", 1, {"esperando_h": 4}),
    ("Follow-up · Sem resposta", 9, {}), ("Follow-up · Sem resposta", 9, {"esperando_h": 4}), ("Monitoramento", 9, {})], 1)] == [
    "fechar", "negociacao", "negociacao", "followups", "negociacao", "novas", "novas", "followups", "negociacao", "monitoramento"]
assert [{k: v for k, v in x.items() if k != "acao"} for x in g.previsoes_dos_itens(its)] == [
    {"quote_id": "c7", "cliente": "Ot", "chance_pct": 85, "motivo": "pediu para emitir"}] and g.previsoes_dos_itens(its)[0]["acao"]
msgs = g.montar_blocos(its, ["Ana", "Bia"], {"Ana": 38000})
txt = "\n\n".join(msgs)
for cli in ("Ana1", "Ze", "Lu", "Mo", "Ni", "Ot", "Pa", "Qu", "Sa", "Tia"):
    assert txt.count("*%s*" % cli) + txt.count(" %s," % cli) + txt.count(" %s\n" % cli) + txt.endswith(" " + cli) == 1, (cli, txt)
assert len(msgs) == 3 and msgs[0].startswith("@Ana · 7 clientes · R$ 38 mil em jogo\n\n🎯 *Prioridades, nesta ordem*\n1. ")
assert msgs[1].startswith("@Bia · 1 cliente") and msgs[2].startswith("🙋 *Sem dono* · @Ana @Bia, quem assumir troca")
assert "1. *Ot* · NAT → SP · R$ 7 mil · 85%\n   → Ligar e fechar o pagamento (pediu para emitir)" in msgs[0]
assert msgs[0].index("*Ot*") < msgs[0].index("*Ana1*")     # fechar: maior prioridade primeiro
assert "\n📋 *Na fila* (1): " in msgs[0] and "🗂️ *Só atualizar o CRM* (1): Ze" in msgs[0] and "🤝 *Puxar do Ana, se tiver folga* (1): Pa" in msgs[1]
assert "5. " in msgs[0] and "6. " not in msgs[0] and "🔥" not in txt and "👉" not in txt
assert g.montar_blocos([], ["Ana"], {}) == ["@Ana · tudo em dia"]
assert len(g.montar_blocos(its, ["Ana", "Bia"], {}, "Amanhã começa por", g.TOP_NOITE)[0].split("\n   → ")) == 4  # 3 acoes
# abertura das 08h: quentes >= 60% por valor esperado, ordem, Luna de hoje
ab = g.abertura_manha(dt.datetime(2026, 12, 8, 8, 0, tzinfo=g.BRT), "Ontem: 2 vendas.", its,
                      [{"proximo_contato": "08/12 09:00"}, {"proximo_contato": "09/12 09:00"}])
assert ab.startswith("☀️ *Bom dia, time* · ter 08/12\nOntem: 2 vendas.") and "💰 *Onde está a venda hoje* (1 quente, R$ 7 mil):\nOt 85% (Ana)" in ab
assert "Luna faz 1 follow-up hoje" in ab and "*Ordem para todos*" in ab
# mencao: '@Nome' vira numero + mentions so para quem tem numero
g.FONES = {"Ana": "5584999990000"}
assert g._para_whatsapp("@Ana · x\n*Sem dono* · @Ana @Bia") == ("@5584999990000 · x\n*Sem dono* · @5584999990000 @Bia", ["5584999990000@c.us"])
assert g._para_whatsapp("@Anabela") == ("@Anabela", [])
# telegram: divide em blocos sem cortar nada
longo = "☀️ topo\n\n" + "\n\n".join("👤 *P%d*\n" % i + "\n\n".join("• linha %d %s" % (j, "x" * 80) for j in range(12)) for i in range(4))
ps = g.partes(longo, 1500)
assert all(len(p) <= 1500 for p in ps) and "\n\n".join(ps) == longo and len(ps) > 1

print("ok")

# revisao de funil (20h30): card do CRM x conversa; VollyChat fora. So Funil Comercial, so etapa valida e diferente.
for it in its:
    it["funil"] = "Recuperação de Venda" if it["id"] == "c10" else "Funil Comercial"
d = {x["cliente"]: x for x in g.divergencias_funil(its)}
# Lu: etapa certa = coluna atual; Ni: etapa inventada pela IA; sem etapa_certa: nada
assert set(d) == {"Mo"}, d
assert d["Mo"] == {"dono": "Ana", "cliente": "Mo", "acao": "mover de Follow-up · Sem resposta para Emissão (aprovou e mandou dados em 09/12)"}
bl = g.anexar_funil(["@Ana · 3 clientes\n\nx", "🙋 *Sem dono* · quem assumir"], [d["Mo"], {"dono": None, "cliente": "Kim", "acao": "y"},
                                                                               {"dono": "Caio", "cliente": "Teo", "acao": "z"}])
assert bl[0].endswith("🧭 *Funil: card do CRM x conversa* (1)\n• *Mo*: " + d["Mo"]["acao"])
assert bl[1].endswith("• *Kim*: y") and bl[2].startswith("@Caio · funil")
print("ok: revisao de funil")

# monitoramento: todo o time avalia a cada 2 dias
ag = dt.datetime(2026, 12, 8, 11, tzinfo=dt.timezone.utc)
cs = {"q1": {"cliente": "ana", "coluna": "Monitoramento", "dias_na_coluna": 9},   # avaliada ha 3 dias
      "q2": {"cliente": "Rui", "coluna": "Monitoramento", "dias_na_coluna": 5},   # nunca avaliada
      "q3": {"cliente": "Lia", "coluna": "Monitoramento", "dias_na_coluna": 9},   # avaliada ontem: fica
      "q4": {"cliente": "Teo", "coluna": "Monitoramento", "dias_na_coluna": 0},   # entrou hoje: fica
      "q5": {"cliente": "Gil", "coluna": "Proposta Enviada", "dias_na_coluna": 9}}
mv = g.monitoramento_vencido(cs, {"q1": ag - dt.timedelta(days=3), "q3": ag - dt.timedelta(days=1)}, ag)
assert [x["cliente"] for x in mv] == ["Rui", "ana"], mv
l = g.linha_monitoramento(mv)[1]
assert "(2)" in l and "Rui (nunca avaliado)" in l and "Ana (há 3 dias)" in l
assert g.linha_monitoramento([]) == []
print("ok: monitoramento")

# par de tarefas de monitoramento: um concluiu -> o outro sai concluido
tk = [{"id": "a1", "group_id": "g1", "status": "concluida", "title": "Ana | Monitoramento"},
      {"id": "a2", "group_id": "g1", "status": "pendente", "title": "Ana | Monitoramento"},
      {"id": "b1", "group_id": "g2", "status": "pendente", "title": "Rui | Monitoramento"},
      {"id": "b2", "group_id": "g2", "status": "pendente", "title": "Rui | Monitoramento"},
      {"id": "c1", "group_id": "g3", "status": "concluida", "title": "Transferencia"},
      {"id": "c2", "group_id": "g3", "status": "todo", "title": "Transferencia"}]   # outra tarefa: nao mexe
assert g.irmas_para_concluir(tk) == ["a2"]
assert "Rui" in g.linha_monitoramento([{"cliente": "rui", "dias": 3, "avaliado": True}], noite=True)[1]
print("ok: par de monitoramento")
