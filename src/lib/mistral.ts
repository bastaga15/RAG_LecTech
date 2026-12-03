// Client minimal de l'API Mistral (https://docs.mistral.ai/api/) : pas de SDK,
// deux appels HTTP suffisent.

const API_URL = "https://api.mistral.ai/v1";

export const EMBEDDING_MODEL = "mistral-embed";
export const CHAT_MODEL = "mistral-small-latest";

type ChatMessage = { role: "system" | "user" | "assistant"; content: string };

function headers(): HeadersInit {
  return {
    "Content-Type": "application/json",
    Authorization: `Bearer ${process.env.MISTRAL_API_KEY}`,
  };
}

export async function embed(text: string): Promise<number[]> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 10000);
  try {
    const res = await fetch(`${API_URL}/embeddings`, {
      method: "POST",
      headers: headers(),
      body: JSON.stringify({ model: EMBEDDING_MODEL, input: [text] }),
      signal: controller.signal,
    });
    if (!res.ok) throw new Error(`Embedding service unavailable (${res.status})`);
    const data = await res.json();
    return data.data[0].embedding;
  } finally {
    clearTimeout(timeout);
  }
}

/**
 * Lance une complétion en streaming. La requête part tout de suite (une erreur de l'API
 * est levée ici, avant toute réponse au client) ; le générateur renvoyé produit ensuite
 * les morceaux de texte au fil de l'eau.
 */
export async function streamChat(
  messages: ChatMessage[],
  options: { temperature: number; maxTokens: number }
): Promise<AsyncGenerator<string>> {
  const res = await fetch(`${API_URL}/chat/completions`, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify({
      model: CHAT_MODEL,
      messages,
      temperature: options.temperature,
      max_tokens: options.maxTokens,
      stream: true,
    }),
  });
  if (!res.ok || !res.body) throw new Error(`Chat service unavailable (${res.status})`);
  return readDeltas(res.body);
}

async function* readDeltas(body: ReadableStream<Uint8Array>): AsyncGenerator<string> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    // Un événement par ligne : « data: {...} », terminé par « data: [DONE] ».
    const lines = buffer.split("\n");
    buffer = lines.pop() ?? "";
    for (const line of lines) {
      const payload = line.replace(/^data:\s*/, "").trim();
      if (!payload || payload === "[DONE]") continue;
      let parsed;
      try {
        parsed = JSON.parse(payload);
      } catch {
        continue; // ligne de keep-alive ou commentaire SSE
      }
      const content = parsed.choices?.[0]?.delta?.content;
      if (typeof content === "string" && content) yield content;
    }
  }
}
