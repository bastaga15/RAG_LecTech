import { Ratelimit } from "@upstash/ratelimit";
import { Redis } from "@upstash/redis";
import { type Chunk, findTopChunks } from "@/lib/embeddings";
import { embed, streamChat } from "@/lib/mistral";
import systemPrompt from "@/lib/system-prompt.json";
import { readFile } from "fs/promises";
import { join } from "path";

let ratelimit: Ratelimit | null = null;
if (process.env.UPSTASH_REDIS_REST_URL && process.env.UPSTASH_REDIS_REST_TOKEN) {
  ratelimit = new Ratelimit({
    redis: Redis.fromEnv(),
    limiter: Ratelimit.slidingWindow(20, "1 h"),
    analytics: false,
  });
}

let cachedChunks: Chunk[] | null = null;

async function getChunks(): Promise<Chunk[]> {
  if (cachedChunks) return cachedChunks;
  const filePath = join(process.cwd(), "data", "embeddings.json");
  const raw = await readFile(filePath, "utf-8");
  cachedChunks = JSON.parse(raw) as Chunk[];
  return cachedChunks;
}

const SYSTEM_PROMPT = systemPrompt.system;

const SECURITY_HEADERS = {
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
  "Referrer-Policy": "strict-origin-when-cross-origin",
};

export async function POST(request: Request) {
  try {
    // Rate limiting
    if (ratelimit) {
      const forwarded = request.headers.get("x-forwarded-for");
      const ip = forwarded ? forwarded.split(",")[0].trim() : "anonymous";
      const { success } = await ratelimit.limit(ip);
      if (!success) {
        return new Response(
          JSON.stringify({ error: "Too many requests. Please try again later." }),
          { status: 429, headers: { "Content-Type": "application/json", ...SECURITY_HEADERS } }
        );
      }
    }

    const body = await request.json();
    const message = typeof body?.message === "string" ? body.message.trim() : "";
    if (!message || message.length > 1000) {
      return new Response(
        JSON.stringify({ error: "Invalid message" }),
        { status: 400, headers: { "Content-Type": "application/json", ...SECURITY_HEADERS } }
      );
    }

    // Embed the question
    const queryEmbedding = await embed(message);

    // Find relevant chunks
    const chunks = await getChunks();
    if (chunks[0]?.embedding.length !== queryEmbedding.length) {
      // L'index a été calculé avec un autre modèle : relancer scripts/build-embeddings.py
      throw new Error("Embedding dimension mismatch");
    }
    const topChunks = findTopChunks(queryEmbedding, chunks, 5);

    const context = topChunks
      .map((c, i) => `[Extrait ${i + 1}, article « ${c.title} », ${c.date}]\n${c.text}`)
      .join("\n\n");

    // Articles distincts dont viennent les extraits, dans l'ordre de pertinence
    const sources = [
      ...new Map(topChunks.map((c) => [c.slug, { slug: c.slug, title: c.title }])).values(),
    ];

    // Stream from Mistral
    const stream = await streamChat(
      [
        { role: "system", content: SYSTEM_PROMPT },
        {
          role: "user",
          content: `<context>\n${context}\n</context>\n\nQuestion : ${message}`,
        },
      ],
      { temperature: 0.3, maxTokens: 1024 }
    );

    // Return as SSE stream
    const encoder = new TextEncoder();
    const readable = new ReadableStream({
      async start(controller) {
        // Les articles cités partent en premier, pour que l'interface puisse les afficher
        controller.enqueue(encoder.encode(`data: ${JSON.stringify({ sources })}\n\n`));
        try {
          for await (const text of stream) {
            controller.enqueue(encoder.encode(`data: ${JSON.stringify({ text })}\n\n`));
          }
          controller.enqueue(encoder.encode("data: [DONE]\n\n"));
          controller.close();
        } catch (error) {
          controller.error(error);
        }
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
  } catch {
    return new Response(
      JSON.stringify({ error: "Internal server error" }),
      { status: 500, headers: { "Content-Type": "application/json", ...SECURITY_HEADERS } }
    );
  }
}
