"""Manda o convite de indicacao (banner + texto) no WhatsApp de um cedente, pelo OpenWA, na sessao do numero da agencia.

Disparado pelo botao "Enviar convite afiliado" de /cedentes (workflow convite-cedente.yml). Recebe so o id do cedente:
o repo do Actions e publico, entao nome e telefone saem do Supabase aqui dentro e nunca vao para input nem log.
"""
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

PAINEL = "https://lf-viagens-admin.vercel.app"
LEGENDA_MAX = 1024  # limite do OpenWA para caption; texto maior vai numa segunda mensagem


def montar(modelo, nome_completo, link):
    partes = (nome_completo or "").split()
    nome = partes[0] if partes else ""
    texto = modelo.replace("{nome}", nome).replace("{link}", link)
    if not nome:
        texto = re.sub(r", (?=[!,.?])", "", texto)
    return texto if "{link}" in modelo else "%s\n\n%s" % (texto, link)


def envios(chat, texto, imagem):
    if len(texto) <= LEGENDA_MAX:
        return [("send-image", {"chatId": chat, "url": imagem, "caption": texto})]
    return [("send-image", {"chatId": chat, "url": imagem}), ("send-text", {"chatId": chat, "text": texto})]


def _pedir(url, headers, corpo=None, timeout=60):
    dados = None if corpo is None else json.dumps(corpo).encode()
    req = urllib.request.Request(url, data=dados, headers=dict({"content-type": "application/json"}, **headers))
    return urllib.request.urlopen(req, timeout=timeout).read()


def _cedente(cid):
    base, chave = os.environ["SUPABASE_WEB_URL"].rstrip("/"), os.environ["SUPABASE_WEB_SERVICE_KEY"]
    q = urllib.parse.urlencode({"id": "eq." + cid, "select": "nome_completo,telefone,status,ativo,codigo_indicacao"})
    linhas = json.loads(_pedir("%s/rest/v1/cedentes?%s" % (base, q), {"apikey": chave, "authorization": "Bearer " + chave}))
    if not linhas:
        raise RuntimeError("cedente nao encontrado")
    return linhas[0]


def enviar(c, modelo, origem):
    fone = re.sub(r"\D", "", c["telefone"] or "")
    if not fone:
        raise RuntimeError("cedente sem telefone")
    if c["status"] != "aprovado" or not c["ativo"] or not c["codigo_indicacao"]:
        raise RuntimeError("cedente nao esta aprovado/ativo ou nao tem link de indicacao")
    if len(fone) <= 11:
        fone = "55" + fone
    url, sessao, chave = os.environ["OPENWA_URL"].rstrip("/"), os.environ.get("OPENWA_SESSION_ID", ""), os.environ["OPENWA_API_KEY"]
    if not sessao:  # sem sessao da agencia nao envia: cair na do Gestor mandaria pelo WhatsApp pessoal, nao o da agencia
        raise RuntimeError("falta o secret OPENWA_SESSION_AGENCIA (sessao do WhatsApp da agencia no OpenWA)")
    api, auth = "%s/api/sessions/%s" % (url, sessao), {"x-api-key": chave}
    chat, pelo_painel = fone + "@c.us", False
    try:  # o check devolve o id certo (9o digito) e, de quebra, diz se esta maquina conecta na VPS
        achado = json.loads(_pedir("%s/contacts/check/%s" % (api, fone), auth, timeout=20))
        if not achado.get("exists"):
            raise RuntimeError("esse numero nao tem WhatsApp")
        chat = achado.get("whatsappId") or chat
    except urllib.error.HTTPError:
        raise
    except urllib.error.URLError:
        pelo_painel = True  # parte das maquinas do Actions nao conecta na VPS: vai pelo painel
    texto = montar(modelo, c["nome_completo"], "%s/convite/%s" % (origem, c["codigo_indicacao"]))
    for rota, corpo in envios(chat, texto, origem + "/banner-convite-cedente.jpg"):
        if pelo_painel:
            _pedir(PAINEL + "/api/whatsapp/enviar", dict(auth, **{"x-openwa-session": sessao, "x-openwa-rota": rota}), corpo)
        else:
            _pedir("%s/messages/%s" % (api, rota), auth, corpo)


def avisar(texto):
    url = "https://api.telegram.org/bot%s/sendMessage" % os.environ["TELEGRAM_TOKEN"]
    _pedir(url, {}, {"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": texto}, timeout=20)


if __name__ == "__main__":
    quem = os.environ["CEDENTE_ID"]
    try:
        c = _cedente(quem)
        quem = c["nome_completo"]
        enviar(c, os.environ["MODELO"], os.environ["ORIGEM"].rstrip("/"))
        print("convite enviado")
    except Exception as e:
        detalhe = "%s %s" % (e, e.read().decode(errors="replace")[:200] if isinstance(e, urllib.error.HTTPError) else "")
        avisar("⚠️ Convite de indicação pode não ter saído no WhatsApp para %s.\n%s\nConfira a conversa antes de reenviar." % (quem, detalhe))
        sys.exit("falhou (detalhe enviado no Telegram)")
