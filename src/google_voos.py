"""Tarifa pagante pelo Google Voos, lida num navegador de verdade.

A API interna (GetShoppingResults) e a pagina sem navegador respondem vazio / "Verifying..." (testado 11/12/2026);
com Chrome de verdade a pagina abre normal. Cada voo da lista tem um aria-label completo, ex.:
  "Preço total a partir de 3034 Reais brasileiros, ida e volta. Voo da Gol e Aerolineas Argentinas com 2 paradas.
   Sai do aeroporto ... às 12:50 do dia ... e chega no aeroporto ... às 09:25 do dia ... Duração total: 20h 35 min.
   Parada (1 de 2) de 4h 25 min no aeroporto ..., emSão Paulo. ..."
E isso que lemos (texto pensado para leitor de tela muda menos que as classes CSS).
Preco sempre para 1 adulto = por pessoa. Em ida e volta e o total da viagem, e paradas/duracao sao da ida.
"""

import base64
import os
import re

URL = "https://www.google.com/travel/flights?tfs=%s&hl=pt-BR&curr=BRL&gl=BR"


def _varint(n):
    out = b""
    while True:
        b, n = n & 0x7F, n >> 7
        if n:
            out += bytes([b | 0x80])
        else:
            return out + bytes([b])


def _campo(num, valor):
    if isinstance(valor, int):
        return _varint(num << 3) + _varint(valor)
    return _varint((num << 3) | 2) + _varint(len(valor)) + valor


def tfs(origens, destinos, ida, volta=None):
    """Parametro `tfs` da URL (protobuf em base64): 1 adulto, economica, so ida ou ida e volta."""
    def trecho(data, de, para):
        corpo = _campo(2, data.encode())
        corpo += b"".join(_campo(13, _campo(2, a.encode())) for a in de)
        corpo += b"".join(_campo(14, _campo(2, a.encode())) for a in para)
        return _campo(3, corpo)
    info = trecho(ida, origens, destinos) + (trecho(volta, destinos, origens) if volta else b"")
    info += _campo(8, 1) + _campo(9, 1) + _campo(19, 1 if volta else 2)
    return base64.urlsafe_b64encode(info).decode().rstrip("=")


def _minutos(h, m):
    return int(h or 0) * 60 + int(m or 0)


def ler_rotulo(t):
    """aria-label de um voo -> dict, ou None se nao for o rotulo de um voo com preco."""
    if not re.match(r"(Preço total )?[Aa] partir de \d", t):
        return None
    preco = re.search(r"(\d+) Reais brasileiros", t)
    cia = re.search(r"Voo (?:direto )?da (.+?)(?: com \d+ parada|\.)", t)
    paradas = 0 if "Voo direto" in t else int((re.search(r"com (\d+) parada", t) or [0, 0])[1])
    horas = re.findall(r"às (\d{1,2}:\d{2})", t)
    dur = re.search(r"Duração total: (?:(\d+) ?h)? ?(?:(\d+) min)?", t)
    conexoes = [(_minutos(h, m), cidade.strip()) for h, m, cidade in  # cidade: "..., emSão Paulo."
                re.findall(r"Parada \(\d+ de \d+\) de (?:(\d+) ?h)? ?(?:(\d+) min)? no aeroporto .+?, em ?([^.]+)\.", t)]
    origem = re.search(r"Sai do aeroporto (.+?) às", t)  # com 2+ aeroportos de saida na busca, diz de qual
    if not preco:
        return None
    return {"valor": float(preco[1]), "cia": cia[1] if cia else None, "paradas": paradas,
            "origem": origem[1].strip() if origem else None,
            "saida": horas[0] if horas else None, "chegada": horas[1] if len(horas) > 1 else None,
            "duracao_min": _minutos(*dur.groups()) if dur else None,
            "maior_conexao_min": max((c[0] for c in conexoes), default=0),
            "conexoes": [c[1] for c in conexoes], "ida_e_volta": "ida e volta" in t}


class GoogleVoos:
    """Um navegador para a rodada toda (abrir o Chrome custa mais que cada busca)."""

    def __enter__(self):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        # Na nuvem roda com tela virtual (xvfb-run) e Chrome com janela, como portais.yml; local, sem janela.
        nuvem = bool(os.environ.get("GITHUB_ACTIONS"))
        self._nav = self._pw.chromium.launch(channel="chrome", headless=not nuvem)
        self._pag = self._nav.new_page(locale="pt-BR")
        return self

    def __exit__(self, *exc):
        self._nav.close()
        self._pw.stop()

    def buscar(self, origens, destinos, ida, volta=None):
        """-> lista de voos (dicts de ler_rotulo). Sem resultado ou desafio anti-robo = lista vazia (nao insiste)."""
        self._pag.goto(URL % tfs(origens, destinos, ida, volta), wait_until="domcontentloaded", timeout=45000)
        try:
            self._pag.wait_for_selector('[aria-label*="Reais brasileiros"]', timeout=20000)
        except Exception:
            return []
        self._pag.wait_for_timeout(1500)  # a lista termina de carregar depois do 1o preco
        rotulos = self._pag.eval_on_selector_all("[aria-label]", "els => els.map(e => e.getAttribute('aria-label'))")
        return [v for v in map(ler_rotulo, rotulos) if v]
