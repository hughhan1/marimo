/* Copyright 2026 Marimo. All rights reserved. */

import { expect, it, vi } from "vitest";
import { listProviderModels } from "../ai";

const aiModels = vi.fn();

vi.mock("../holon", () => ({
  callMarimo: (fn: (tools: { ai_models: typeof aiModels }) => unknown) =>
    fn({ ai_models: aiModels }),
  maybeInNotebook: <A extends object>(args: A) => args,
}));

it.each(["gateway", "gateway?tenant", "gateway#tenant"])(
  "calls ai_models with providerName=%s",
  async (provider) => {
    const catalog = { models: [{ id: "model", name: "Model" }] };
    aiModels.mockResolvedValueOnce(catalog);

    await expect(listProviderModels(provider)).resolves.toEqual(catalog);
    expect(aiModels).toHaveBeenLastCalledWith({ providerName: provider });
  },
);
