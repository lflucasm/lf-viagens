/**
 * Quem vê qual chat na Central. Id de chat privado é o id do usuário (positivo); grupo é negativo.
 * Admin vê tudo; equipe vê grupo liberado e privado que não foi escondido.
 * Sem a lista de escondidos (erro no banco) a equipe não vê privado nenhum: falha fechado.
 */
export function podeVerChat(
  chatId: number,
  a: { admin: boolean; liberados: Set<number>; ocultos: Set<number> | null },
) {
  if (a.admin) return true;
  return chatId > 0 ? a.ocultos !== null && !a.ocultos.has(chatId) : a.liberados.has(chatId);
}
