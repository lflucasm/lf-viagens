import { DEMANDA_JSON_SCHEMA, normalizarDemanda, PROMPT_EXTRACAO_DEMANDA, type Demanda } from "./_demanda";
import { getOpenAI, modeloDaRota } from "./_openai";

/** Lê o print + texto da demanda (extensão e painel da Central). null se a IA não responder. */
export async function extrairDemanda(imagens: string[], textos: string[]): Promise<Demanda | null> {
  const completion = await getOpenAI().chat.completions.create({
    model: modeloDaRota("extract-demanda"),
    temperature: 0,
    messages: [
      { role: "system", content: `${PROMPT_EXTRACAO_DEMANDA}\n\nData de hoje: ${new Date().toLocaleDateString("pt-BR", { timeZone: "America/Sao_Paulo" })}` },
      {
        role: "user",
        content: [
          { type: "text", text: textos.length ? `Mensagens da agência:\n\n${textos.join("\n\n")}` : "A agência mandou só o(s) print(s) a seguir." },
          ...imagens.map((b64) => ({
            type: "image_url" as const,
            image_url: { url: b64.startsWith("data:") ? b64 : `data:image/jpeg;base64,${b64}` },
          })),
        ],
      },
    ],
    response_format: {
      type: "json_schema",
      json_schema: { name: "demanda_emissao", schema: DEMANDA_JSON_SCHEMA, strict: true },
    },
  });
  const raw = completion.choices[0]?.message?.content;
  return raw ? normalizarDemanda(JSON.parse(raw)) : null;
}
