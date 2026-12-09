import Groq from "groq-sdk";
import { type Chunk, findTopChunks } from "@/lib/embeddings";
import systemPrompt from "@/lib/system-prompt.json";
import { readFile } from "fs/promises";
import { join } from "path";

const groq = new Groq({ apiKey: process.env.GROQ_API_KEY });

let cachedChunks: Chunk[] | null = null;

async function getChunks(): Promise<Chunk[]> {
  if (cachedChunks) return cachedChunks;
  const filePath = join(process.cwd(), "data", "embeddings.json");
  const raw = await readFile(filePath, "utf-8");
  cachedChunks = JSON.parse(raw) as Chunk[];
  return cachedChunks;
}

async function embedQuery(text: string): Promise<number[]> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 10000);

  try {
    const res = await fetch(
      `https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-001:embedContent?key=${process.env.GOOGLE_AI_API_KEY}`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          content: { parts: [{ text }] },
        }),
        signal: controller.signal,
      }
    );
    if (!res.ok) {
      throw new Error("Embedding service unavailable");
    }
    const data = await res.json();
    return data.embedding.values;
  } finally {
    clearTimeout(timeout);
  }
}

// Consignes partagées avec l'évaluation (eval/run_eval.py)
const SYSTEM_PROMPT = systemPrompt.system;

const SECURITY_HEADERS = {
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
  "Referrer-Policy": "strict-origin-when-cross-origin",
};

export async function POST(request: Request) {
  try {
    const body = await request.json();
    const message = typeof body?.message === "string" ? body.message.trim() : "";
    if (!message || message.length > 1000) {
      return new Response(
        JSON.stringify({ error: "Invalid message" }),
        { status: 400, headers: { "Content-Type": "application/json", ...SECURITY_HEADERS } }
      );
    }

    // Embed the question
    const queryEmbedding = await embedQuery(message);

    // Find relevant chunks
    const chunks = await getChunks();
    const topChunks = findTopChunks(queryEmbedding, chunks, 5);

    const context = topChunks
      .map((c, i) => `[Extrait ${i + 1}, article « ${c.title} », ${c.date}]\n${c.text}`)
      .join("\n\n");

    // Articles distincts dont viennent les extraits, dans l'ordre de pertinence
    const sources = [
      ...new Map(topChunks.map((c) => [c.slug, { slug: c.slug, title: c.title }])).values(),
    ];

    // Stream from Groq (gpt-oss-120b : un modèle à raisonnement, effort bas pour rester rapide)
    const stream = await groq.chat.completions.create({
      model: "openai/gpt-oss-120b",
      reasoning_effort: "low",
      messages: [
        { role: "system", content: SYSTEM_PROMPT },
        {
          role: "user",
          content: `<context>\n${context}\n</context>\n\nQuestion : ${message}`,
        },
      ],
      stream: true,
      temperature: 0.3,
      max_tokens: 2048,
    });

    // Return as SSE stream
    const encoder = new TextEncoder();
    const readable = new ReadableStream({
      async start(controller) {
        // Les articles cités partent en premier, pour que l'interface puisse les afficher
        controller.enqueue(encoder.encode(`data: ${JSON.stringify({ sources })}\n\n`));
        for await (const chunk of stream) {
          const text = chunk.choices[0]?.delta?.content || "";
          if (text) {
            controller.enqueue(encoder.encode(`data: ${JSON.stringify({ text })}\n\n`));
          }
        }
        controller.enqueue(encoder.encode("data: [DONE]\n\n"));
        controller.close();
      },
    });

    return new Response(readable, {
      headers: {
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache",
        Connection: "keep-alive",
        ...SECURITY_HEADERS,
      },
    });
  } catch (error) {
    // Visible dans les journaux de Vercel (Logs) : sans cela, la cause d'un 500 est introuvable.
    console.error("Chat request failed:", error);
    return new Response(
      JSON.stringify({ error: "Internal server error" }),
      { status: 500, headers: { "Content-Type": "application/json", ...SECURITY_HEADERS } }
    );
  }
}
