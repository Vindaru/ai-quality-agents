/**
 * Model access for the agents.
 *
 * Default provider is "mock": the agents run their deterministic rule engines
 * only, so CI is reproducible, offline and free. With QE_LLM_PROVIDER=anthropic
 * the agents also ask Claude for the parts rules cannot do (free-text
 * requirements, unbound steps, ambiguous heals). Model output is never trusted
 * directly: it lands as a draft that must typecheck, pass, and be reviewed.
 */
import Anthropic from "@anthropic-ai/sdk";

export interface Llm {
  readonly name: string;
  /** Returns the model's text, or null when no model is configured. */
  complete(system: string, prompt: string): Promise<string | null>;
}

class MockLlm implements Llm {
  readonly name = "mock (rule engines only)";
  async complete(): Promise<string | null> {
    return null;
  }
}

class AnthropicLlm implements Llm {
  readonly name: string;
  private readonly client = new Anthropic(); // ANTHROPIC_API_KEY or an `ant auth login` profile
  constructor(private readonly model = process.env.QE_LLM_MODEL ?? "claude-opus-5-5") {
    this.name = `anthropic:${model}`;
  }

  async complete(system: string, prompt: string): Promise<string | null> {
    // Server-side fallback: if the model declines, the API retries on a fallback model in the same call.
    const response = await this.client.beta.messages.create({
      model: this.model,
      max_tokens: 16000,
      system,
      output_config: { effort: "medium" },
      betas: ["server-side-fallback-2026-07-01"],
      fallbacks: "default",
      messages: [{ role: "user", content: prompt }],
    } as Anthropic.Beta.Messages.MessageCreateParamsNonStreaming);
    if (response.stop_reason === "refusal") return null;
    return response.content.map((b) => (b.type === "text" ? b.text : "")).join("");
  }
}

export function llmFromEnv(): Llm {
  return process.env.QE_LLM_PROVIDER === "anthropic" ? new AnthropicLlm() : new MockLlm();
}

/** Pull the first JSON value out of a model reply (models sometimes wrap it in a code fence). */
export function extractJson<T>(text: string): T | null {
  const fenced = /```(?:json)?\s*([\s\S]*?)```/.exec(text);
  const candidate = fenced ? fenced[1]! : text;
  const start = candidate.search(/[[{]/);
  if (start < 0) return null;
  try {
    return JSON.parse(candidate.slice(start)) as T;
  } catch {
    return null;
  }
}
