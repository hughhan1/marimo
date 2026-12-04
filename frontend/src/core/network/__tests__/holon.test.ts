/* Copyright 2026 Marimo. All rights reserved. */

import * as holonRuntime from "holon-sh/runtime";
import { ToolCallError } from "holon-sh/runtime";
import { describe, expect, it, vi } from "vitest";
import { HTTPError, prettyError } from "@/utils/errors";
import { callMarimo } from "../holon";

const runtime = vi.hoisted(() => ({
  getMcpURL: () => new URL("http://localhost/mcp"),
  httpURL: new URL("http://localhost"),
  headers: () => ({}),
}));

vi.mock("../../runtime/config", () => ({
  getRuntimeManager: () => runtime,
}));

vi.mock("holon-sh/runtime", async (importOriginal) => {
  const actual = await importOriginal<typeof import("holon-sh/runtime")>();
  return {
    ...actual,
    bindApps: vi.fn(actual.bindApps),
  };
});

function failed(result: ToolCallError["result"]) {
  return callMarimo(async () => {
    throw new ToolCallError("marimo", "kernel_run", result);
  });
}

describe("callMarimo", () => {
  it.each([403, 409])(
    "preserves status %i and the server's explanation",
    async (status) => {
      const problem = {
        type: "https://marimo.io/problems/conflict",
        title: "Refused",
        status,
        detail: "The notebook is read-only",
      };
      const result = {
        resultType: "complete" as const,
        isError: true as const,
        content: [{ type: "text" as const, text: JSON.stringify(problem) }],
      };
      await expect(failed(result)).rejects.toMatchObject({
        status,
        cause: problem,
      });
      await expect(
        failed({ ...result, content: [], structuredContent: problem }),
      ).rejects.toMatchObject({ status, cause: problem });
    },
  );

  it("does not trust a malformed problem's status", async () => {
    const text = JSON.stringify({ status: "403", title: "Refused" });
    const error = await failed({
      resultType: "complete",
      isError: true,
      content: [{ type: "text", text }],
    }).catch((error: unknown) => error);
    expect(error).toBeInstanceOf(HTTPError);
    expect(error).toMatchObject({ status: 500 });
    expect(prettyError(error)).toBe(text);
  });

  it("preserves transport failures", async () => {
    const failure = new TypeError("fetch failed");
    await expect(
      callMarimo(async () => {
        throw failure;
      }),
    ).rejects.toBe(failure);
  });

  it("includes both httpURL and cross-origin mcpUrl origins in fileOrigins", async () => {
    vi.resetModules();
    runtime.httpURL = new URL("http://app.internal:2718/");
    runtime.getMcpURL = () => new URL("http://mcp.internal:2718/mcp");
    const bindSpy = vi.mocked(holonRuntime.bindApps);
    bindSpy.mockClear();
    const { getMarimo } = await import("../holon");
    await getMarimo();
    expect(bindSpy).toHaveBeenCalledWith(
      expect.anything(),
      expect.anything(),
      expect.objectContaining({
        marimo: expect.objectContaining({
          endpoint: new URL("http://mcp.internal:2718/mcp"),
          fileOrigins: ["http://app.internal:2718", "http://mcp.internal:2718"],
        }),
      }),
    );
  });
});
