"""Teste rapido do gestor de atendimento (dados sinteticos). Uso: python3 testes/test_gestor_atendimento.py"""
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

# saida da IA: previsao de card inexistente cai, chance limitada a 0-100
msg, prev, apr = g.validar({"mensagem": " oi ", "aprendizados": "", "previsoes": [
    {"quote_id": "aaaaaaaa", "cliente": "Ana", "chance_pct": 130, "motivo": ""},
    {"quote_id": "inventad", "cliente": "X", "chance_pct": 90, "motivo": ""}]}, {"aaaaaaaa"})
assert msg == "oi" and [p["chance_pct"] for p in prev] == [100] and apr == ""
try:
    g.validar({"mensagem": "  ", "previsoes": [], "aprendizados": ""}, set())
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

print("ok")
