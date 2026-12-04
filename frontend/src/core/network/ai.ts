/* Copyright 2026 Marimo. All rights reserved. */

import { callMarimo, maybeInNotebook } from "./holon";

export function listProviderModels(provider: string) {
  return callMarimo((tools) =>
    tools.ai_models(maybeInNotebook({ providerName: provider })),
  );
}
