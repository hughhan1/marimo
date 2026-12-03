/* Copyright 2026 Marimo. All rights reserved. */

import { ToolError } from "#marimo-mcp";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { HTTPError, prettyError } from "@/utils/errors";
import { callMarimo, createMcpCaller } from "../mcp";

const mockRuntimeManager = {
  getMcpURL: () => new URL("http://localhost:2718/api/mcp"),
  headers: () => ({
    "Marimo-Session-Id": "session-1",
    "Marimo-Server-Token": "token-1",
  }),
};

vi.mock("@/core/runtime/config", () => ({
  getRuntimeManager: () => mockRuntimeManager,
}));

describe("callMarimo", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  it("maps structured ToolError JSON to HTTPError with status and detail", async () => {
    const toolError = Object.assign(new ToolError("kernel_run failed"), {
      tool: "kernel_run",
      result: {
        isError: true,
        content: [
          {
            type: "text",
            text: JSON.stringify({
              status: 403,
              detail: "edit scope required",
            }),
          },
        ],
      },
    });

    const err = await callMarimo(async () => {
      throw toolError;
    }).catch((error: unknown) => error);

    expect(err).toBeInstanceOf(HTTPError);
    expect((err as HTTPError).status).toBe(403);
    expect(prettyError(err)).toBe("edit scope required");
  });

  it("maps non-JSON ToolError text to 500 HTTPError", async () => {
    const toolError = Object.assign(new ToolError("unexpected boom"), {
      tool: "kernel_run",
      result: {
        isError: true,
        content: [{ type: "text", text: "unexpected boom" }],
      },
    });

    const err = await callMarimo(async () => {
      throw toolError;
    }).catch((error: unknown) => error);

    expect(err).toBeInstanceOf(HTTPError);
    expect((err as HTTPError).status).toBe(500);
    expect(prettyError(err)).toBe("unexpected boom");
  });

  it("passes non-ToolError exceptions through unchanged", async () => {
    const boom = new TypeError("network down");
    await expect(
      callMarimo(async () => {
        throw boom;
      }),
    ).rejects.toBe(boom);
  });

  it("posts JSON-RPC tools/call with MCP and runtime headers", async () => {
    const fetchMock = vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            jsonrpc: "2.0",
            id: 1,
            result: { structuredContent: { ok: true } },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
    );
    globalThis.fetch = fetchMock as typeof globalThis.fetch;

    const controller = new AbortController();
    const result = await createMcpCaller(controller.signal).callTool({
      name: "demo_tool",
      arguments: { count: 2 },
    });

    expect(result).toEqual({ structuredContent: { ok: true } });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [
      string,
      RequestInit,
    ];
    expect(url).toBe("http://localhost:2718/api/mcp");
    expect(init.method).toBe("POST");
    expect(init.signal).toBe(controller.signal);
    const headers = init.headers as Headers;
    expect(headers.get("Marimo-Session-Id")).toBe("session-1");
    expect(headers.get("Marimo-Server-Token")).toBe("token-1");
    expect(headers.get("MCP-Protocol-Version")).toBe("2026-07-28");
    expect(headers.get("Mcp-Method")).toBe("tools/call");
    expect(headers.get("Mcp-Name")).toBe("demo_tool");
    const body = JSON.parse(String(init.body)) as {
      method: string;
      params: {
        name: string;
        arguments: Record<string, unknown>;
        _meta: Record<string, unknown>;
      };
    };
    expect(body.method).toBe("tools/call");
    expect(body.params.name).toBe("demo_tool");
    expect(body.params.arguments).toEqual({ count: 2 });
    expect(body.params._meta["io.modelcontextprotocol/protocolVersion"]).toBe(
      "2026-07-28",
    );
  });

  it("surfaces non-2xx HTTP failures as HTTPError", async () => {
    globalThis.fetch = vi.fn(
      async () =>
        new Response(JSON.stringify({ error: "Invalid server token" }), {
          status: 401,
          statusText: "Unauthorized",
        }),
    ) as typeof globalThis.fetch;

    const err = await createMcpCaller()
      .callTool({ name: "demo_tool" })
      .catch((error: unknown) => error);

    expect(err).toBeInstanceOf(HTTPError);
    expect((err as HTTPError).status).toBe(401);
    expect(prettyError(err)).toBe("Invalid server token");
  });
});
