"""Token do VollyChat (rede falsa). Uso: python3 testes/test_volly_chat_token.py"""
import os
import sys
import tempfile
import types

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import milhasflow
import volly_chat as vc

pasta = tempfile.mkdtemp()
cfg = types.SimpleNamespace(
    supabase_web_url="https://painel", supabase_web_service_key="k", supabase_url="https://volly",
    chat_url="https://chat", chat_refresh_token="semente", caminho_tokens_chat=pasta + "/chat.json",
    caminho_tokens=pasta + "/volly.json")
for caminho in (cfg.caminho_tokens_chat, cfg.caminho_tokens):
    open(caminho, "w").write('{"refresh_token": "velho", "expira_em": 0}')
banco, usados, entrada = {}, [], {"redirectUrl": "https://chat.volly.com.br/sso/callback?sso_code=abc&theme=dark"}


def requisitar(self, url, metodo="GET", corpo=None, cabecalhos=None, autenticado=True):
    if url == vc.CHAT_SSO_URL:
        assert corpo == {"ssoCode": "abc"}
        return {"session": {"accessToken": "a2", "refreshToken": "r2"}}
    usados.append(corpo["refresh_token"])
    if corpo["refresh_token"] == "morto":
        raise vc.ErroVollyChat("refresh_token_already_used")
    return {"access_token": "a1", "refresh_token": "r1"}


def painel_fora(*a):
    raise OSError("sem rede")


vc.VollyChat._requisitar = requisitar
milhasflow.MilhasFlow._requisitar = lambda self, *a, **k: entrada
vc.supabase_rest.select = lambda *a: [banco] if banco else []
vc.supabase_rest.upsert = lambda u, k, t, linhas, on_conflict: banco.update(linhas[0])

banco.update(refresh_token="bom", expira_em=0)
assert vc.VollyChat(cfg)._token() == "a1" and banco["refresh_token"] == "r1"   # renova normal
banco.update(refresh_token="morto", access_token=None, expira_em=0)
assert vc.VollyChat(cfg)._token() == "a2" and banco["refresh_token"] == "r2"   # morto: entra pela Volly e grava

# painel fora do ar: nunca usa o token velho do arquivo nem a semente, nos dois logins
usados.clear()
vc.supabase_rest.select = painel_fora
for cliente, erro in ((vc.VollyChat(cfg), vc.ErroVollyChat), (milhasflow.MilhasFlow(cfg), milhasflow.ErroMilhasFlow)):
    try:
        cliente._token()
        raise AssertionError("usou token sem ler o painel")
    except erro:
        pass
assert usados == []

# sem vaga no chat: erro claro
vc.supabase_rest.select = lambda *a: [dict(refresh_token="morto", expira_em=0)]
entrada = {}
vc.VollyChat._requisitar = lambda self, url, *a, **k: (_ for _ in ()).throw(vc.ErroVollyChat("HTTP 400"))
try:
    vc.VollyChat(cfg)._token()
    raise AssertionError("deveria falhar")
except vc.ErroTokenChatExpirado:
    pass
print("ok")
