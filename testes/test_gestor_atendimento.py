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

# espacos: uma linha em branco entre clientes e antes de secoes; sem '·' solto no fim
bruto = "☀️ *Bom dia*\n👤 *Ana* · R$ 5 mil em jogo\n🌅 *Comece por aqui*\n1️⃣ 💰 *Fechar hoje*\n• *A* (X) → ligar · R$ 1 mil\n• *B* (Y) → ligar ·\n🌤️ *Depois*\n3️⃣ 🆕 *Novas cotações*\n• *C* (Z) → ligar"
assert g.arrumar_espacos(bruto) == (
    "☀️ *Bom dia*\n\n👤 *Ana* · R$ 5 mil em jogo\n🌅 *Comece por aqui*\n1️⃣ 💰 *Fechar hoje*\n• *A* (X) → ligar · R$ 1 mil\n\n"
    "• *B* (Y) → ligar\n\n🌤️ *Depois*\n2️⃣ 🆕 *Novas cotações*\n• *C* (Z) → ligar")

# numeracao por pessoa recomeca e segue em ordem mesmo faltando secao
r = g.arrumar_espacos("👤 *A*\n2️⃣ 🔁 *F*\n• *x* → y.\n4️⃣ 👀 *M*\n👤 *B*\n3️⃣ 🆕 *N*")
assert r.count("1️⃣") == 2 and r.count("2️⃣") == 1 and "3️⃣" not in r and "→ y\n" in r

# equilibrio: so move parado (follow-up/monitoramento), o mais antigo primeiro, ate diferenca de 1; dono fora do pool
def _c(i, dono, col, dias, fu=None):
    return {"id": i, "responsavel": dono, "coluna": col, "dias_na_coluna": dias, "followup": fu}
cs = {i: _c(i, "A", "Follow-Up", d) for i, d in enumerate((1, 9, 5, 3))}
cs["p"] = _c("p", "A", "Proposta Enviada", 99)           # nao se move
cs["d"] = _c("d", "Dono", "Follow-Up", 50)                  # dono nao esta no pool: fica
cs["z"] = _c("z", "B", "Monitoramento", 2)
mov = g.equilibrar(cs, ["A", "B"])
assert mov == [{"de": "A", "para": "B", "qtd": 2}], mov
assert cs[1]["puxar_por"] == cs[2]["puxar_por"] == "B" and cs[1]["responsavel"] == "A"   # sugere: responsavel nao muda
assert "puxar_por" not in cs[0] and "puxar_por" not in cs["p"] and "puxar_por" not in cs["d"]  # os de 9 e 5 dias saem; proposta e dono ficam
assert g.equilibrar(cs, []) == [] and g.equilibrar(cs, ["A"]) == []

assert g.arrumar_espacos("• *A* → x\n🤝 *Puxar*").endswith("\n\n🤝 *Puxar*")

r = g.linha_equilibrio("👤 *Y*\n• *a* → b\n👥 *Sem dono*\n• *c* → d", [{"de": "Ana", "para": "Carla", "qtd": 3}])
assert "\n\n🤝 *Sugestão para equilibrar a fila*: Ana está com mais cards: Carla, puxe 3 para você" in r and r.index("🤝") < r.index("👥")

# checagem do meio-dia: so passa do limite, por dono, sem card vira quem falou por ultimo; vazio = None
g.ATENDENTES = ["Ana", "Carla"]
cs = {"1": {"id": "c1", "cliente": "Zé", "coluna": "Aguardando Atendimento", "horas_na_coluna": 5, "titulo": "NAT > SP", "responsavel": "Ana"},
      "2": {"id": "c2", "cliente": "Li", "coluna": "Aguardando Atendimento", "horas_na_coluna": 1, "titulo": "X", "responsavel": "Ana"},
      "3": {"id": "c3", "cliente": "Velho", "coluna": "Aguardando Atendimento", "horas_na_coluna": 300, "titulo": "Y", "responsavel": "Ana"}}
es = [{"contato": "Bia Souza", "card": None, "horas_esperando": 4, "ultimo_do_time": "EQUIPE(Carla)"},
      {"contato": "Rui", "card": None, "horas_esperando": 6, "ultimo_do_time": "EQUIPE(celular)"},
      {"contato": "Edu", "card": None, "horas_esperando": 2, "ultimo_do_time": None}]
m = g.checagem_meio(cs, es)
assert "👤 *Ana*" in m and "• *Zé* · NAT > SP\n👉 Responder agora (cotação nova parada há 5h)" in m
assert "Li" not in m and "Velho" not in m and "Edu" not in m                       # novo demais, velho demais, espera curta
assert "👤 *Carla*" in m and "*Bia* · sem card no CRM" in m                         # primeiro nome, dono = quem falou por ultimo
assert "👥 *Sem dono*" in m and "*Rui*" in m and "👉 Assumir e responder (cliente esperando há 6h)" in m      # celular nao e dono
assert g.checagem_meio({}, []) is None
# dono do negocio nao e atendente -> Sem dono; espera acima de 48h fica para o briefing; mesmo cliente 1 vez
m2 = g.checagem_meio({"9": {"id": "c9", "cliente": "Nina", "coluna": "Follow-Up", "titulo": "T", "responsavel": "Lucas"}},
                     [{"contato": "Nina", "card": "c9", "horas_esperando": 10, "ultimo_do_time": "EQUIPE(Lucas)"},
                      {"contato": "Velha", "card": None, "horas_esperando": 70, "ultimo_do_time": None}])
assert "👤 *Lucas*" not in m2 and "👥 *Sem dono*" in m2 and "Velha" not in m2
m3 = g.checagem_meio({"1": cs["1"], "5": {"id": "c5", "cliente": "Zé", "coluna": "Aguardando Atendimento", "horas_na_coluna": 9, "titulo": "Outro", "responsavel": "Ana"}}, [])
assert m3.count("*Zé*") == 1 and "há 9h" in m3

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
assert b.startswith("🛎️ *Pós-venda*") and "• *Rita* · SP > MIA · Reembolso · esperando há 5h\n👉 Abrir o pedido" in b
assert "etiqueta PV" in b and "embarca amanhã" in b
assert b.index("Rita") < b.index("Leo")
# embarque/check-in/viajando ficam no CRM: so entram clientes pedindo algo
assert "Embarque em" not in b and "Viajando" not in b and "Gil" not in b and "Eva" not in b and "ABC123" not in b
assert g.bloco_pos_venda(cards_pv, []) == "" and g.bloco_pos_venda([], []) == ""
msg = "👤 *Ana*\n• x\n\n👥 *Sem dono*\n• y\n\n🤖 *Luna*"
assert g.inserir_bloco(msg, b).index("🛎️") < g.inserir_bloco(msg, b).index("👥") and g.inserir_bloco(msg, "") == msg
assert g.inserir_bloco("👤 *Ana*\n• x", b).endswith(b)
# meio: so pos-venda esperando >= 2h; pos-venda sozinho ja gera mensagem
m4 = g.checagem_meio({}, [], conv_pv + [{"contato": "Zed", "tipos": ["Check-in"], "card": "T", "embarque_em_dias": 1, "horas_esperando": 1}])
assert "*Rita*" in m4 and "Zed" not in m4 and "Leo" not in m4
# perda definitiva (desistiu/comprou fora) nao vira follow-up; preco e "nao respondeu" continuam
assert all(g.perda_definitiva(m) for m in ("Desistiu da viagem", "Comprou direto com a companhia", "Comprou com concorrente", "Usou milhas proprias"))
assert not any(g.perda_definitiva(m) for m in (None, "Preço acima do orçamento", "Não respondeu mais", "Aguardando resposta de terceiros"))
assert g.perda_definitiva("Não respondeu mais", "cliente disse que desistiu") and not g.perda_definitiva(None, None)
# copia de teste (so_whatsapp): sem OpenWA configurado nunca cai no Telegram (a nuvem ja manda la)
_antes = {k: os.environ.pop(k, None) for k in ("OPENWA_URL", "OPENWA_SESSION_ID", "OPENWA_API_KEY", "WHATSAPP_GRUPO_TIME")}
canal, erro = g.entregar("x", so_whatsapp=True)
assert canal is None and "OpenWA" in erro
os.environ.update({k: v for k, v in _antes.items() if v is not None})

# fila por pessoa e secao: ninguem some, cada cliente 1 vez, 3 por secao + "Na fila" da propria secao
g.ATENDENTES, g.EX_EQUIPE = ["Ana", "Bia"], set()
def _k(i, cli, col, dono, dias=1, **kw):
    return dict({"id": i, "cliente": cli, "client_id": cli, "titulo": "T" + i, "coluna": col, "responsavel": dono,
                 "dias_na_coluna": dias, "valor": 1000 * int(i[1:]), "followup": None}, **kw)
cs = {k: c for k, c in ((c["id"], c) for c in [
    _k("c1", "Ana1", "Emissão", "Ana"), _k("c2", "Ze", "Follow-Up", "Ana", 9), _k("c3", "Ze", "Monitoramento", "Ana", 2),
    _k("c4", "Lu", "Follow-Up", "Ana"), _k("c5", "Mo", "Follow-Up", "Ana"), _k("c6", "Ni", "Follow-Up", "Ana"),
    _k("c7", "Ot", "Proposta Enviada", "Ana"), _k("c8", "Pa", "Monitoramento", "Ana", 30, puxar_por="Bia"),
    _k("c9", "Qu", "Aguardando Atendimento", None), _k("c10", "Ra", "Perdido Recente", None, followup="agendado 2099-01-01"),
    _k("c11", "Sa", "Monitoramento", "Ana", esperando_h=5)])}
g.unir_por_cliente(cs)
assert "c3" not in cs and cs["c2"]["cards_do_cliente"] == 2                       # Ze: fica o follow-up, 1 vez so
its = g.itens_da_fila(cs, [{"id": "conv-1", "contato": "tia", "horas_esperando": 4, "dono": None},
                           {"id": "conv-2", "contato": "Fornecedor", "dono": None}])
assert "c10" not in {i["id"] for i in its}                                        # perdido recente agendado: em dia
ia = [{"id": "c7", "assunto": "NAT → SP", "acao": "ligar e fechar o pagamento.", "motivo": "pediu para emitir",
       "secao": "fechar", "chance_pct": 85, "prioridade": 90},
      {"id": "c2", "assunto": "x", "acao": "y", "motivo": "z", "secao": "ignorar", "chance_pct": None, "prioridade": 1},
      {"id": "c4", "assunto": "a", "acao": "b", "motivo": "c", "secao": "novas", "chance_pct": None, "prioridade": 50},
      {"id": "conv-2", "assunto": "", "acao": "", "motivo": "", "secao": "ignorar", "chance_pct": None, "prioridade": 0}]
its = g.aplicar_ia(its, ia)
sec = {i["id"]: i["secao"] for i in its}
assert sec["c7"] == "fechar" and sec["c2"] == "demais" and sec["c4"] == "followups"  # card nao e ignorado; coluna manda
assert sec["c8"] == "puxar" and sec["c11"] == "followups" and "conv-2" not in sec and sec["conv-1"] == "novas"
assert g.previsoes_dos_itens(its) == [{"quote_id": "c7", "cliente": "Ot", "chance_pct": 85, "motivo": "pediu para emitir"}]
txt = g.arrumar_espacos(g.montar_blocos(its, ["Ana", "Bia"], {"Ana": 38000}))
for cli in ("Ana1", "Ze", "Lu", "Mo", "Ni", "Ot", "Pa", "Qu", "Sa", "Tia"):
    assert txt.count("*%s*" % cli) + txt.count(" %s," % cli) + txt.count(" %s\n" % cli) + txt.endswith(" " + cli) == 1, (cli, txt)
assert "👤 *Ana* · 7 clientes · R$ 38 mil em jogo" in txt and "👤 *Bia* · 1 cliente" in txt
assert "• *Ot* · NAT → SP · R$ 7 mil · 🔥 85%\n👉 Ligar e fechar o pagamento (pediu para emitir)" in txt
assert "➕ *Na fila (1)*:" in txt and "🤝 *Puxar do Ana (se tiver folga)*" in txt and "👥 *Sem dono*" in txt
assert txt.index("1️⃣ 💰") < txt.index("2️⃣ 🔁") < txt.index("3️⃣ 🧹") < txt.index("👤 *Bia*") and "(Emissão há 1 dia)" in txt
assert "\n👥 *Sem dono* · quem tiver folga assume e troca o responsável no CRM\n🌤️ *Depois*\n1️⃣ 🆕" in txt
assert g.montar_blocos([], ["Ana"], {}) == "👤 *Ana* · tudo em dia ✅"
assert (g._reais(850), g._reais(3600), g._reais(38200), g._reais(0), g._reais(None)) == ("R$ 850", "R$ 3,6 mil", "R$ 38 mil", "", "")
# telegram: divide em blocos sem cortar nada
longo = "☀️ topo\n\n" + "\n\n".join("👤 *P%d*\n" % i + "\n\n".join("• linha %d %s" % (j, "x" * 80) for j in range(12)) for i in range(4))
ps = g.partes(longo, 1500)
assert all(len(p) <= 1500 for p in ps) and "\n\n".join(ps) == longo and len(ps) > 1

print("ok")
