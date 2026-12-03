/* Copyright 2026 Marimo. All rights reserved. */

import { type Caller, type Client, client, ToolError } from "#marimo-mcp";
import { z } from "zod";
import { HTTPError } from "@/utils/errors";
import { getRuntimeManager } from "../runtime/config";

const MCP_PROTOCOL_VERSION = "2026-07-28";

const MCP_META = {
  "io.modelcontextprotocol/protocolVersion": MCP_PROTOCOL_VERSION,
  "io.modelcontextprotocol/clientInfo": {
    name: "marimo-frontend",
    version: "0.0.0",
  },
  "io.modelcontextprotocol/clientCapabilities": {},
} as const;

const Failure = z.looseObject({
  status: z.number(),
  detail: z.unknown().optional(),
});

const TextPart = z.object({
  type: z.literal("text"),
  text: z.string(),
});

const JsonRpcEnvelope = z.object({
  result: z.record(z.string(), z.unknown()).optional(),
  error: z
    .object({
      code: z.number(),
      message: z.string(),
    })
    .optional(),
});

let nextRequestId = 1;

export function createMcpCaller(signal?: AbortSignal): Caller {
  return {
    async callTool({ name, arguments: args }) {
      const runtimeManager = getRuntimeManager();
      const headers = new Headers(runtimeManager.headers());
      headers.set("Content-Type", "application/json");
      headers.set("Accept", "application/json, text/event-stream");
      headers.set("MCP-Protocol-Version", MCP_PROTOCOL_VERSION);
      headers.set("Mcp-Method", "tools/call");
      headers.set("Mcp-Name", name);

      const response = await fetch(runtimeManager.getMcpURL().toString(), {
        method: "POST",
        headers,
        signal,
        body: JSON.stringify({
          jsonrpc: "2.0",
          id: nextRequestId++,
          method: "tools/call",
          params: {
            name,
            arguments: args ?? {},
            _meta: MCP_META,
          },
        }),
      });

      if (!response.ok) {
        const text = await response.text();
        let body: unknown = text;
        try {
          body = JSON.parse(text);
        } catch {
          // Keep raw text body when response is not JSON.
        }
        const message =
          typeof body === "object" &&
          body !== null &&
          "error" in body &&
          typeof body.error === "string"
            ? body.error
            : response.statusText;
        throw new HTTPError(response.status, message, body);
      }

      const envelope = JsonRpcEnvelope.parse(await response.json());
      if (envelope.error) {
        throw new HTTPError(500, envelope.error.message, {
          detail: envelope.error.message,
        });
      }
      if (!envelope.result) {
        throw new HTTPError(500, "Empty MCP response", {
          detail: "Empty MCP response",
        });
      }
      return envelope.result;
    },
  };
}

const defaultTools = client(createMcpCaller());

type Tools = Client;

function extractToolErrorText(error: ToolError): string {
  const content = error.result.content;
  if (!Array.isArray(content)) {
    return error.message;
  }
  const parts: string[] = [];
  for (const item of content) {
    const parsed = TextPart.safeParse(item);
    if (parsed.success) {
      parts.push(parsed.data.text);
    }
  }
  return parts.join("\n") || error.message;
}

/** Calls one of the editor's MCP tools, failing as the HTTP route it replaced did. */
export async function callMarimo<T>(
  call: (tools: Tools) => Promise<T>,
  options?: { signal?: AbortSignal },
): Promise<T> {
  const tools = options?.signal
    ? client(createMcpCaller(options.signal))
    : defaultTools;
  try {
    return await call(tools);
  } catch (error) {
    if (!(error instanceof ToolError)) {
      throw error;
    }
    const text = extractToolErrorText(error);
    let parsed: unknown;
    try {
      parsed = JSON.parse(text);
    } catch {
      throw new HTTPError(500, "Tool call failed", { detail: text });
    }
    const failure = Failure.safeParse(parsed);
    if (!failure.success) {
      throw new HTTPError(500, "Tool call failed", { detail: text });
    }
    const { status, ...body } = failure.data;
    const message =
      typeof body.detail === "string" ? body.detail : "Tool call failed";
    throw new HTTPError(status, message, body);
  }
}
