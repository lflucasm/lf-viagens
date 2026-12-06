# Pós-venda: etiquetas, bloco do gestor e texto da Luna (06/12/2026)

Regra: **todo pós-venda é do dono da agência** (remarcação, check-in, assento, bagagem, reembolso, qualquer pedido de cliente com passagem emitida). Atendente não assume pós-venda.

## Etiquetas criadas no VollyChat (teal, grupo Pós-venda)
| Etiqueta | Quando aplicar (também é o critério da IA Organizadora) |
|---|---|
| **Pós-venda** | Guarda-chuva: cliente que já comprou pede qualquer serviço depois da venda. Vai junto com a etiqueta do tipo. |
| PV Remarcação | Remarcação, troca de data/voo, mudança de nome ou trecho. Voo mudado pela companhia: usar também *Alteração de voo*. |
| PV Check-in | Check-in, cartão de embarque, quando o check-in abre. |
| PV Assento | Marcar/trocar assento, assentos juntos. |
| PV Reembolso | Cancelamento, reembolso, estorno ou crédito. |
| PV Bagagem | Bagagem extra/despachada, franquia, extravio. |
| PV Outros | Qualquer outro pedido de quem já comprou. |

As etiquetas antigas **Alteração de voo** e **Cancelamento/Reembolso** continuam e o gestor as conta como pós-venda (Remarcação e Reembolso).

## O que o gestor faz com isso (src/gestor_atendimento.py)
- Bloco `🛎️ *Pós-venda*` gerado em código (a IA não escreve), na manhã, na checagem das 13h30 e no resumo da noite:
  - 💬 *Clientes pedindo*: conversa com etiqueta PV (ou cliente com viagem perto no funil Pós-Venda esperando resposta, sem etiqueta). Mostra o tipo, há quanto tempo espera e a ação.
  - 🚨 *Embarque em até 72h* e 📅 *3 a 7 dias*: cards do funil Pós-Venda com companhia, localizador e data (o voo vem de `flights` da cotação).
  - 🧳 *Viajando agora*.
- Esses clientes saem da fila dos atendentes e de "Sem dono".
- Na checagem das 13h30 o pós-venda entra se o cliente espera há 2h ou mais.
- O nome no cabeçalho vem do secret opcional `GESTOR_POS_VENDA` (sem ele o título sai só "Pós-venda").

## Texto para a Luna (colar em Configurar IA > Conhecimento, no fim do bloco de pós-venda)
O que está hoje no contexto da Luna (seção B5 de `2026-11-07-contexto-ia-volly.md`) fica; acrescentar:

```
Etiquetas de pós-venda: se a conversa tem a etiqueta "Pós-venda" ou "PV Remarcação / PV Check-in / PV Assento / PV Reembolso / PV Bagagem / PV Outros", o cliente já comprou e o pós-venda é cuidado diretamente pelo dono da agência.
- Responda no máximo uma vez, curta: diga que o pedido (cite o tipo: remarcação, check-in, assento, reembolso ou bagagem) já foi encaminhado e que a equipe responde em breve. Não explique regra de companhia nem prometa prazo, valor ou resultado.
- Nunca confirme que algo foi feito (check-in, assento, remarcação, reembolso) sem a equipe ter confirmado na conversa.
- Não ofereça serviço extra (upsell), não faça follow-up proativo e não peça avaliação enquanto a conversa tiver etiqueta PV.
- Se o cliente pedir pós-venda e a conversa ainda não tiver etiqueta, aplique "Pós-venda" e a etiqueta do tipo, e transfira para a equipe.
- Embarque em até 72 horas, voo cancelado ou problema no aeroporto: aplique também "Urgente".
```

Opcional (mais rígido): colocar as etiquetas PV em *Não atender contatos com estas etiquetas*. Aí a Luna fica totalmente calada nessas conversas e o cliente só ouve o dono. Não foi feito porque o cliente pode ficar sem nenhum retorno enquanto espera.
